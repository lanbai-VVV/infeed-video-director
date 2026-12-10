#!/usr/bin/env python3
"""Submit and recover authorized MAGI-2 jobs through Sand AI's official APIs."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
from urllib import error, parse, request
import uuid


BASE_URL = "https://api.sand.ai"
ENDPOINTS = {
    "native": "/v2/generations",
    "ark": "/compatible/ark/api/v3/contents/generations/tasks",
    "batch": "/v2/batches",
}
RATIOS = {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
MEDIA_LIMITS = {"image": 10, "video": 5, "audio": 5}
MEDIA_BYTE_LIMITS = {"image": 29_999_999, "video": 200_000_000, "audio": 15_000_000}
MEDIA_TYPES = {
    "image": {"jpeg", "jpg", "png", "webp", "bmp", "tiff", "gif", "heic", "heif"},
    "video": {"mp4", "mov"},
    "audio": {"wav", "mp3"},
}
TERMINAL = {"succeeded", "failed", "canceled", "cancelled", "expired", "finished"}
MIB = 1024 * 1024


class Problem(Exception):
    pass


class ApiProblem(Problem):
    def __init__(self, method, endpoint, status=None, payload=None, headers=None):
        payload = payload if isinstance(payload, dict) else {}
        details = payload.get("details")
        self.generation_id = details.get("generation_id") if isinstance(details, dict) else None
        issue = payload.get("error", payload)
        code = safe_token(issue.get("code")) if isinstance(issue, dict) else None
        self.status = status
        self.retryable = status in (None, 429, 500, 502, 503, 504)
        self.request_id = safe_token(headers.get("X-Request-Id")) if headers else None
        self.location = headers.get("Location") if headers else None
        outcome = f"HTTP {status}" if status else "network or incomplete response"
        description = " ".join(part for part in (outcome, code, self.request_id) if part)
        super().__init__(f"{method} {endpoint}: {description}")


def safe_token(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", value) else None


def task_id(value):
    if type(value) is int:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) and int(value) < 2**63:
        return value
    raise Problem("Expected a positive int64 ID without leading zeros.")


def https_url(value):
    if isinstance(value, str) and value and len(value) <= 8192 and not re.search(r"[\s\x00-\x1f\x7f#]", value):
        try:
            url = parse.urlsplit(value)
            if url.scheme == "https" and url.hostname and url.username is None and url.password is None:
                return value
        except ValueError:
            pass
    raise Problem("Expected a public HTTPS URL without credentials or fragment.")


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpsRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


app_open = request.build_opener(NoRedirect()).open
download_open = request.build_opener(HttpsRedirect()).open


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Problem("JSON field is repeated.")
        result[key] = value
    return result


def decode(text):
    return json.loads(text, object_pairs_hook=unique_object)


def check_fields(value, allowed, context):
    if not isinstance(value, dict) or value.keys() - set(allowed):
        raise Problem(f"{context} has an invalid object or unsupported field.")


def check_media_url(value, kind, inline):
    if isinstance(value, str) and value.startswith("asset://"):
        task_id(value.removeprefix("asset://"))
    elif isinstance(value, str) and value.startswith("data:"):
        if not inline or kind == "video" or not re.fullmatch(
            rf"data:{kind}/(?:{'|'.join(sorted(MEDIA_TYPES[kind] | ({'mpeg', 'x-wav'} if kind == 'audio' else set())))});base64,[A-Za-z0-9+/]+={{0,2}}",
            value,
        ):
            raise Problem("Unsupported inline media URL. Use an uploaded asset or public HTTPS URL.")
        payload = value.split(",", 1)[1]
        padding = len(payload) - len(payload.rstrip("="))
        if len(payload) % 4 or len(payload) // 4 * 3 - padding > MEDIA_BYTE_LIMITS[kind]:
            raise Problem("Inline media has invalid base64 padding or exceeds its byte limit.")
    else:
        https_url(value)


def check_generation(body, route):
    ark = route == "ark"
    content_field = "content" if ark else "parts"
    ratio_field = "ratio" if ark else "aspectRatio"
    audio_field = "generate_audio" if ark else "generateAudio"
    enhancement_field = "enhance_prompt" if ark else "enhancePrompt"
    allowed = {"model", content_field, "duration", ratio_field, "resolution", audio_field, enhancement_field, "seed"}
    if ark:
        allowed.add("omni_reference_task_type")
    check_fields(body, allowed, "Generation body")
    if body.get("model") != "magi-2":
        raise Problem("Set model to magi-2.")
    if type(body.get("duration")) is not int or not 4 <= body["duration"] <= 30:
        raise Problem("Set duration to an integer from 4 to 30 seconds.")
    ratio = body.get(ratio_field)
    if not isinstance(ratio, str) or ratio not in RATIOS:
        raise Problem(f"Set {ratio_field} to one of {', '.join(sorted(RATIOS))}.")
    resolution = body.get("resolution")
    if resolution is not None and resolution != "1080p" and not (not ark and isinstance(resolution, str) and not resolution.strip()):
        raise Problem("MAGI-2 supports 1080p.")
    body["resolution"] = "1080p"
    if ark and body.get("omni_reference_task_type", "auto") != "auto":
        raise Problem("Only omni_reference_task_type=auto is supported.")
    if ark and body.get(enhancement_field) is None:
        body[enhancement_field] = False
    body.setdefault(enhancement_field, False)
    body.setdefault(audio_field, True)
    for field in (audio_field, enhancement_field):
        if type(body[field]) is not bool:
            raise Problem(f"{field} must be true or false.")
    if "seed" in body and (type(body["seed"]) is not int or not -1 <= body["seed"] < 2**32):
        raise Problem("seed must be -1 or an integer from 0 through 4294967295.")

    parts = body.get(content_field)
    if not isinstance(parts, list) or not 1 <= len(parts) <= 21:
        raise Problem(f"{content_field} must contain 1–21 items.")
    text_count = 0
    media = {kind: 0 for kind in MEDIA_LIMITS}
    frame_roles = set()
    implicit_frame = False
    for part in parts:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text":
            check_fields(part, {"type", "text"}, "Text part")
            value = part.get("text")
            if not isinstance(value, str) or not value.strip() or len(value) > 15000:
                raise Problem("Each prompt must be nonblank and at most 15,000 Unicode characters.")
            text_count += 1
            continue

        for media_kind in media:
            if kind == (f"{media_kind}_url" if ark else f"reference_{media_kind}"):
                break
        else:
            raise Problem("Unsupported generation part type.")
        field = kind if ark else media_kind
        check_fields(part, {"type", field, "role"} if ark else {"type", field}, "Media part")
        source = part.get(field)
        check_fields(source, {"url"} if ark else {"assetId", "url"}, "Media source")
        if len(source) != 1:
            raise Problem("Give exactly one source for each media part.")
        if "assetId" in source:
            if not isinstance(source["assetId"], str):
                raise Problem("assetId must be a decimal string.")
            task_id(source["assetId"])
        else:
            check_media_url(source["url"], media_kind, route in ("ark", "batch"))
        if ark:
            role = part.get("role")
            if media_kind == "image" and role in ("first_frame", "last_frame", None):
                if role is None:
                    implicit_frame = True
                role = role or "first_frame"
                part["role"] = role
                if role in frame_roles:
                    raise Problem("Frame roles must be used once each.")
                frame_roles.add(role)
                continue
            if role != f"reference_{media_kind}":
                raise Problem("Ark reference media must use the corresponding reference role.")
        media[media_kind] += 1

    if text_count > 1 or (text_count != 1 and (not ark or not (frame_roles or any(media.values())))):
        raise Problem("Add a single nonblank text part. Ark media-only requests may omit it.")
    if implicit_frame and len(frame_roles) != 1:
        raise Problem("Specify both frame roles explicitly when supplying two frames.")
    if frame_roles and ("first_frame" not in frame_roles or any(media.values())):
        raise Problem("Use a first frame, optionally a last frame, and no general references in frame mode.")
    if any(media[kind] > limit for kind, limit in MEDIA_LIMITS.items()):
        raise Problem("At most 10 images, 5 videos, and 5 audio references are allowed.")
    return body


def normalized(route, path):
    if route != "batch":
        if path.stat().st_size > 64_000_000:
            raise Problem("Input JSON exceeds 64,000,000 bytes.")
        body = check_generation(decode(path.read_text(encoding="utf-8-sig")), route)
        chunk = encode(body)
        if route == "ark" and (len(chunk) > 64_000_000 or non_media_size(chunk, body["content"], route) > 2 * MIB):
            raise Problem("Ark request exceeds its total or non-media byte limit.")
        yield chunk
        return

    if path.stat().st_size > 200 * MIB:
        raise Problem("Batch input exceeds 200 MiB.")
    seen = set()
    size = 0
    with path.open(encoding="utf-8-sig") as source:
        for line_no, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = decode(line)
                check_fields(row, {"custom_id", "body"}, "Batch row")
                custom_id = row.get("custom_id")
                if not isinstance(custom_id, str) or not custom_id.strip() or len(custom_id) > 64 or re.search(r"[\x00-\x1f\x7f-\x9f]", custom_id):
                    raise Problem("custom_id must be nonblank, at most 64 characters, and contain no control characters.")
                if custom_id in seen:
                    raise Problem("custom_id is repeated.")
                seen.add(custom_id)
                if len(seen) > 50000:
                    raise Problem("At most 50,000 generation items are allowed.")
                check_generation(row.get("body"), route)
                chunk = encode(row)
                if non_media_size(chunk, row["body"]["parts"], route) > 2 * MIB:
                    raise Problem("Batch item exceeds 2 MiB of non-media data.")
                size += len(chunk)
                if size > 200 * MIB:
                    raise Problem("Normalized batch input exceeds 200 MiB.")
            except (Problem, ValueError) as exc:
                raise Problem(f"Batch line {line_no}: {exc}") from None
            yield chunk
    if not seen:
        raise Problem("Batch input contains no generation items.")


def non_media_size(chunk, parts, route):
    media_size = 0
    for part in parts:
        kind = part["type"]
        if kind != "text":
            field = kind if route == "ark" else kind.removeprefix("reference_")
            url = part[field].get("url", "")
            if url.startswith("data:"):
                media_size += len(url) - url.index(",") - 1
    return len(chunk) - media_size


@contextmanager
def atomic_file(path):
    fd, temporary_path = tempfile.mkstemp(prefix=".sand-", dir=path.parent)
    temporary = Path(temporary_path)
    try:
        with os.fdopen(fd, "wb") as file:
            yield file
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def signature(chunks, file=None):
    digest = hashlib.sha256()
    count = 0
    for chunk in chunks:
        digest.update(chunk)
        if file is not None:
            file.write(chunk)
        count += 1
    return {"sha256": digest.hexdigest(), "count": count}


def save_json(path, value):
    with atomic_file(path) as file:
        file.write(encode(value))


def state_path(job):
    return job / "state.json"


def load_state(job):
    path = state_path(job)
    if not path.is_file():
        raise Problem("Job has no state.json. Use a new directory to prepare, or attach a verified ID.")
    state = decode(path.read_bytes())
    if state.get("route") not in ENDPOINTS:
        raise Problem("Unrecognized route in job state.")
    return state


@contextmanager
def submission_lock(job):
    with (job / ".submit.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Problem("Another process is already submitting or attaching this job.") from None
        yield


def input_path(job, route):
    return job / ("input.jsonl" if route == "batch" else "request.json")


def prepare(route, source, job, window):
    job.mkdir(parents=True)
    saved = input_path(job, route)
    try:
        with atomic_file(saved) as file:
            state = signature(normalized(route, source), file=file)
    except (Problem, OSError, ValueError, TypeError):
        with suppress(OSError):
            job.rmdir()
        raise
    state.update(route=route, phase="prepared")
    if route == "batch":
        state.update(idempotency_key=str(uuid.uuid4()), completion_window=window or "72h")
    save_json(state_path(job), state)
    return state


def api_key():
    key = os.environ.get("SAND_API_KEY", "").strip()
    if not key or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise Problem("Set a valid SAND_API_KEY in the local process environment.")
    return key


@contextmanager
def api_response(method, endpoint, *, data=None, headers=None):
    request_headers = {"Authorization": f"Bearer {api_key()}", **(headers or {})}
    req = request.Request(BASE_URL + endpoint, data=data, headers=request_headers, method=method)
    try:
        with app_open(req, timeout=60) as response:
            yield response
    except error.HTTPError as exc:
        try:
            body = decode(exc.read(64 * 1024))
        except (ValueError, Problem, OSError, HTTPException):
            body = None
        finally:
            exc.close()
        raise ApiProblem(method, endpoint, exc.code, body, exc.headers) from None
    except (OSError, HTTPException):
        raise ApiProblem(method, endpoint) from None


def api_json(method, endpoint, **options):
    with api_response(method, endpoint, **options) as response:
        try:
            value = decode(response.read(2 * MIB))
            if not isinstance(value, dict):
                raise ValueError
        except (ValueError, Problem, OSError, HTTPException):
            raise ApiProblem(method, endpoint, headers=response.headers) from None
        return value, response.headers


def multipart(path, name, fields=()):
    boundary = uuid.uuid4().hex
    prefix = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode("ascii")
    field_parts = [f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}' for key, value in fields]
    suffix = ("".join(field_parts) + f"\r\n--{boundary}--\r\n").encode("ascii")

    def body():
        yield prefix
        with path.open("rb") as file:
            while chunk := file.read(MIB):
                yield chunk
        yield suffix

    return body(), {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(prefix) + path.stat().st_size + len(suffix)),
    }


def upload(path):
    extension = path.suffix.lower().removeprefix(".")
    for media_kind, extensions in MEDIA_TYPES.items():
        if extension in extensions:
            break
    else:
        raise Problem("Unsupported asset filename extension.")
    size = path.stat().st_size
    if not 0 < size <= MEDIA_BYTE_LIMITS[media_kind]:
        raise Problem(f"Invalid {media_kind} file size. Maximum {MEDIA_BYTE_LIMITS[media_kind]} bytes.")
    data, headers = multipart(path, f"reference.{extension}")
    value, _ = api_json("POST", "/v1/assets", data=data, headers=headers)
    return {"assetId": task_id(value.get("id")), "type": media_kind}


def creation_id(value, location, endpoint):
    with suppress(Problem):
        return task_id(value)
    expected_path = endpoint + "/"
    if isinstance(location, str):
        path = location.removeprefix(BASE_URL)
        if path.startswith(expected_path):
            return task_id(path.removeprefix(expected_path))
    raise Problem("Sand did not return a valid task ID.")


def submit(route, source, job, window):
    api_key()
    if not job.exists():
        prepare(route, source, job, window)
    with submission_lock(job):
        state = load_state(job)
        if state["route"] != route or (window is not None and state.get("completion_window") != window):
            raise Problem("Route or completion window differs from the saved job.")
        if "sha256" not in state:
            raise Problem("This job only records an attached ID. Use status or resume for that ID.")
        saved = input_path(job, route)
        with saved.open("rb") as file:
            saved_sha = signature(iter(lambda: file.read(MIB), b""))["sha256"]
        source_sha = signature(normalized(route, source))["sha256"]
        if saved_sha != state["sha256"] or source_sha != saved_sha:
            raise Problem("Input differs from the saved request. Prepare a separate job for a revised request.")
        if "id" in state:
            return state
        if state["phase"] == "rejected":
            raise Problem("Sand rejected the submission. Resolve the reported error before retrying with a new job directory.")
        if state["phase"] != "prepared" and route != "batch":
            raise Problem("Single generation may have been submitted. Use attach with a verified original ID.")
        key_hash = hashlib.sha256(api_key().encode("ascii")).hexdigest()
        if route == "batch" and state.get("credential_sha256", key_hash) != key_hash:
            raise Problem("Use the original credential for an uncertain Batch submission, or attach a verified batch ID.")

        if route == "batch":
            state["credential_sha256"] = key_hash
            data, headers = multipart(saved, "input.jsonl", [("completionWindow", state["completion_window"])])
            headers["Idempotency-Key"] = state["idempotency_key"]
        else:
            data = saved.read_bytes()
            headers = {"Content-Type": "application/json"}
        state["phase"] = "submitting"
        save_json(state_path(job), state)
        endpoint = ENDPOINTS[route]
        try:
            result, response_headers = api_json("POST", endpoint, data=data, headers=headers)
            state["id"] = creation_id(result.get("id"), response_headers.get("Location"), endpoint)
            state["phase"] = "submitted"
            request_id = safe_token(response_headers.get("X-Request-Id"))
            if request_id:
                state["request_id"] = request_id
            state.pop("last_error", None)
        except ApiProblem as exc:
            state["phase"] = "uncertain" if exc.status is None or exc.status >= 500 or (route == "batch" and exc.status == 429) else "rejected"
            if exc.request_id:
                state["request_id"] = exc.request_id
            state["last_error"] = str(exc)
            with suppress(Problem):
                response_id = exc.generation_id if route == "native" else None
                state["id"] = creation_id(response_id, exc.location if exc.status is None else None, endpoint)
                state["phase"] = "submitted"
            save_json(state_path(job), state)
            if "id" not in state:
                raise
        except Problem:
            state["phase"] = "uncertain"
            save_json(state_path(job), state)
            raise Problem("Sand replied without a valid task ID. Recover the original ID before generating again.") from None
        save_json(state_path(job), state)
        return state


def attach(route, identifier, job):
    identifier = task_id(identifier)
    job.mkdir(parents=True, exist_ok=True)
    with submission_lock(job):
        state = load_state(job) if state_path(job).is_file() else {"route": route}
        if state["route"] != route or state.get("id", identifier) != identifier:
            raise Problem("This job already records a different route or ID.")
        state.update(id=identifier, phase="submitted")
        save_json(state_path(job), state)
    return state


def task_endpoint(state):
    if "id" not in state:
        raise Problem("No accepted task ID. Attach a verified ID to resume the original job.")
    return f"{ENDPOINTS[state['route']]}/{task_id(state['id'])}"


def get_status(state):
    return api_json("GET", task_endpoint(state))[0]


def status_view(state, payload):
    result = {"route": state["route"], "id": state["id"], "status": payload.get("status")}
    for field in ("progress", "pause", "finishReason", "expiresAt"):
        if field in payload:
            result[field] = payload[field]
    if isinstance(payload.get("error"), dict):
        result["error_code"] = safe_token(payload["error"].get("code"))
    return result


def save_response(response, path):
    length = response.headers.get("Content-Length")
    written = 0
    with atomic_file(path) as file:
        while chunk := response.read(MIB):
            file.write(chunk)
            written += len(chunk)
        if length is not None and written != int(length):
            raise OSError("Incomplete response stream.")
    return written


def batch_result(state, job):
    if state["route"] != "batch":
        raise Problem("Result manifests are available for Batch jobs only.")
    manifest = job / "result.jsonl"
    with api_response("GET", task_endpoint(state) + "/result") as response:
        size = save_response(response, manifest)
    return {"manifest": str(manifest), "bytes": size}


def download_video(url, path):
    if path.is_file() and path.stat().st_size:
        return
    req = request.Request(https_url(url))
    try:
        with download_open(req, timeout=60) as response:
            if not save_response(response, path):
                raise OSError("Empty video download.")
    except error.HTTPError as exc:
        exc.close()
        raise ApiProblem("GET", "video download", exc.code) from None
    except (OSError, HTTPException):
        raise ApiProblem("GET", "video download") from None


def video_url(route, payload):
    if route == "ark":
        return (payload.get("content") or {}).get("video_url")
    return (payload.get("output") or {}).get("videoUrl")


def download_batch(state, job):
    manifest = Path(batch_result(state, job)["manifest"])
    videos = job / "videos"
    videos.mkdir(exist_ok=True)
    mapping = {}
    failed = []
    with manifest.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            row = decode(line)
            if row.get("status") != "succeeded":
                continue
            identifier = row["custom_id"]
            stem = re.sub(r"[^A-Za-z0-9_-]", "_", identifier)[:32].strip("_") or "clip"
            digest = hashlib.sha256(identifier.encode("utf-8")).hexdigest()
            path = videos / f"{stem}-{digest}.mp4"
            try:
                try:
                    download_video(video_url("native", row), path)
                except ApiProblem as exc:
                    if exc.status not in (401, 403, 404, 410) or row.get("task_id") is None:
                        raise
                    generation = get_status({"route": "native", "id": row["task_id"]})
                    download_video(video_url("native", generation), path)
            except Problem as exc:
                failed.append({"custom_id": identifier, "error": str(exc)})
            else:
                mapping[identifier] = path.relative_to(job).as_posix()
    save_json(job / "downloads.json", {"files": mapping, "download_failures": failed})
    return {"manifest": str(manifest), "downloads": str(job / "downloads.json"), "downloaded": len(mapping), "download_failed": len(failed)}


def download(state, job, payload=None):
    if state["route"] == "batch":
        return download_batch(state, job)
    payload = payload if payload is not None else get_status(state)
    view = status_view(state, payload)
    if view["status"] != "succeeded":
        return view
    url = video_url(state["route"], payload)
    if not url:
        raise Problem("Generation succeeded, but Sand did not deliver a downloadable video URL.")
    path = job / "video.mp4"
    download_video(url, path)
    return {**view, "video": str(path)}


def resume(state, job, wait_seconds):
    deadline = time.monotonic() + wait_seconds
    interval = 30 if state["route"] == "batch" else 10
    backoff = 0
    while True:
        try:
            payload = get_status(state)
            view = status_view(state, payload)
            if view["status"] in ("succeeded", "finished"):
                return {**view, **download(state, job, payload)}
            if view["status"] in TERMINAL or view.get("pause"):
                return view
            backoff = 0
            delay = interval
        except ApiProblem as exc:
            if not exc.retryable:
                raise
            backoff = min(2 * backoff, 60) if backoff else 10
            delay = min(60, backoff + random.uniform(0, 2))
            view = {"route": state["route"], "id": state["id"], "retryable_error": str(exc)}
        if time.monotonic() + delay > deadline:
            return view
        time.sleep(delay)


def completion_window(value):
    if re.fullmatch(r"[1-9][0-9]{0,2}h", value) and int(value[:-1]) <= 168:
        return value
    raise argparse.ArgumentTypeError("Use a window from 1h through 168h.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate_cmd = commands.add_parser("validate", help="Check a request locally without calling Sand.")
    validate_cmd.add_argument("route", choices=ENDPOINTS)
    validate_cmd.add_argument("input", type=Path)
    for command in ("prepare", "submit"):
        cmd = commands.add_parser(command)
        cmd.add_argument("route", choices=ENDPOINTS)
        cmd.add_argument("input", type=Path)
        cmd.add_argument("job", type=Path)
        cmd.add_argument("--completion-window", type=completion_window, help="Batch only. Default 72h.")
    upload_cmd = commands.add_parser("upload", help="Upload one authorized local reference and print its assetId.")
    upload_cmd.add_argument("file", type=Path)
    attach_cmd = commands.add_parser("attach", help="Associate a previously verified Sand task ID with a local job.")
    attach_cmd.add_argument("route", choices=ENDPOINTS)
    attach_cmd.add_argument("id")
    attach_cmd.add_argument("job", type=Path)
    recover_cmd = commands.add_parser("recover", help="Check and download a verified task by route and ID without submitting.")
    recover_cmd.add_argument("route", choices=ENDPOINTS)
    recover_cmd.add_argument("id")
    for command in ("status", "download", "result"):
        commands.add_parser(command).add_argument("job", type=Path)
    for cmd in (commands.add_parser("resume"), recover_cmd):
        cmd.add_argument("job", type=Path)
        cmd.add_argument("--wait-seconds", type=int, default=300, help="Polling budget, default 300. Use 0 for one check.")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            result = signature(normalized(args.route, args.input))
        elif args.command in ("prepare", "submit"):
            if args.completion_window is not None and args.route != "batch":
                raise Problem("--completion-window is available for Batch only.")
            action = prepare if args.command == "prepare" else submit
            result = action(args.route, args.input, args.job, args.completion_window)
        elif args.command == "upload":
            result = upload(args.file)
        elif args.command == "attach":
            result = attach(args.route, args.id, args.job)
        elif args.command in ("resume", "recover"):
            if args.wait_seconds < 0:
                raise Problem("--wait-seconds must be zero or greater.")
            if args.command == "recover":
                api_key()
                state = attach(args.route, args.id, args.job)
            else:
                state = load_state(args.job)
            result = resume(state, args.job, args.wait_seconds)
        else:
            state = load_state(args.job)
            if args.command == "status":
                result = status_view(state, get_status(state)) if "id" in state else state
            elif args.command == "result":
                result = batch_result(state, args.job)
            else:
                result = download(state, args.job)
        print(json.dumps({key: value for key, value in result.items() if key != "credential_sha256"}, indent=2))
        return int(bool(result.get("download_failed") or result.get("retryable_error")))
    except (Problem, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
