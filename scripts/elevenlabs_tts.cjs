#!/usr/bin/env node
'use strict';

// User-owned Windows credential is opened only inside the process, never printed.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const https = require('node:https');
const { execFileSync } = require('node:child_process');

function usage() {
  return 'Usage: elevenlabs_tts.cjs --list-voices [--page-token TOKEN] | --text-file FILE --voice-id ID --out FILE.mp3 [--model-id ID] [--language CODE] [--dry-run]';
}

function parseArgs(args) {
  const options = {};
  const valued = new Set(['--text-file', '--voice-id', '--out', '--model-id', '--language', '--page-token']);
  const flags = new Set(['--list-voices', '--dry-run', '--help', '--credential-stdin']);
  for (let i = 0; i < args.length; i++) {
    const name = args[i];
    if (flags.has(name)) {
      if (options[name]) throw new Error(`Duplicate option: ${name}`);
      options[name] = true;
    } else if (valued.has(name)) {
      if (options[name] !== undefined || !args[i + 1] || args[i + 1].startsWith('--')) throw new Error(`Missing or duplicate option: ${name}`);
      options[name] = args[++i];
    } else {
      throw new Error(`Unknown option: ${name}`);
    }
  }
  if (options['--list-voices'] && (options['--text-file'] || options['--out'] || options['--voice-id'] || options['--dry-run'])) throw new Error('Voice listing cannot be combined with speech generation.');
  return options;
}

function buildSpeechRequest(text, voiceId, modelId, language) {
  if (typeof text !== 'string' || !text.trim()) throw new Error('Narration text is empty.');
  if (!/^[A-Za-z0-9_-]{1,100}$/.test(voiceId || '')) throw new Error('A valid voice ID is required.');
  if (!/^[A-Za-z0-9_-]{1,100}$/.test(modelId || '')) throw new Error('A valid model ID is required.');
  if (language && !/^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$/.test(language)) throw new Error('Language must be a language code, e.g. en or hi.');
  const payload = { text, model_id: modelId };
  // The provider documents language_code as unsupported for multilingual_v2.
  if (language && modelId !== 'eleven_multilingual_v2') payload.language_code = language;
  return { requestPath: `/v1/text-to-speech/${encodeURIComponent(voiceId)}/with-timestamps?output_format=mp3_44100_128`, payload };
}

function readCredential(fromStdin) {
  if (fromStdin) {
    if (process.stdin.isTTY) throw new Error('The credential must be supplied through the private launcher.');
    const value = fs.readFileSync(0, 'utf8').trim();
    if (!value) throw new Error('The private launcher did not provide a credential.');
    return value;
  }
  if (process.platform !== 'win32') throw new Error('The stored ElevenLabs credential requires the Windows user account that saved it.');
  const powershell = 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe';
  const source = [
    "$ErrorActionPreference='Stop'",
    'Add-Type -AssemblyName System.Security',
    "$p=Join-Path $env:USERPROFILE '.codex\\skills\\elevenlabs-local-stt\\private\\api-key.dpapi'",
    '$b=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($p),$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)',
    'try { [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); [Console]::Write([Text.Encoding]::UTF8.GetString($b)) } finally { [Array]::Clear($b,0,$b.Length) }',
  ].join('; ');
  try {
    const encoded = Buffer.from(source, 'utf16le').toString('base64');
    const key = execFileSync(powershell, ['-NoProfile', '-NonInteractive', '-EncodedCommand', encoded], { encoding: 'utf8', windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], timeout: 15000 }).trim();
    if (!key) throw new Error('empty');
    return key;
  } catch (_) {
    throw new Error('Could not read the existing encrypted ElevenLabs credential in this Windows session.');
  }
}

function requestJson(method, requestPath, key, payload) {
  return new Promise((resolve, reject) => {
    const data = payload ? Buffer.from(JSON.stringify(payload), 'utf8') : null;
    const headers = { 'xi-api-key': key, accept: 'application/json' };
    if (data) { headers['content-type'] = 'application/json'; headers['content-length'] = data.length; }
    const req = https.request({ hostname: 'api.elevenlabs.io', path: requestPath, method, headers, timeout: 120000 }, (res) => {
      const chunks = [];
      let size = 0;
      res.on('data', (chunk) => {
        size += chunk.length;
        if (size > 25 * 1024 * 1024) { req.destroy(new Error('Response exceeded the local size limit.')); return; }
        chunks.push(chunk);
      });
      res.on('error', reject);
      res.on('end', () => {
        let body;
        try { body = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
        catch (_) { reject(new Error(`ElevenLabs returned a non-JSON response (HTTP ${res.statusCode || 'unknown'}).`)); return; }
        resolve({ status: res.statusCode, body, requestId: res.headers['request-id'] || res.headers['x-request-id'] || null });
      });
    });
    req.on('timeout', () => req.destroy(new Error('ElevenLabs request timed out; do not automatically resubmit.')));
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

function validateOutputPaths(out) {
  const output = path.resolve(out || '');
  if (!out || path.extname(output).toLowerCase() !== '.mp3') throw new Error('A new .mp3 output path is required.');
  const marker = output + '.request.json';
  const alignment = output + '.alignment.json';
  for (const item of [output, marker, alignment]) {
    if (fs.existsSync(item)) throw new Error(`Output or request record already exists: ${path.basename(item)}. Inspect it before any new paid request.`);
  }
  return { output, marker, alignment };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args['--help']) { process.stdout.write(usage() + '\n'); return; }
  if (args['--list-voices']) {
    const params = new URLSearchParams({ page_size: '100' });
    if (args['--page-token']) params.set('next_page_token', args['--page-token']);
    const result = await requestJson('GET', `/v2/voices?${params}`, readCredential(args['--credential-stdin']), null);
    if (result.status !== 200 || !Array.isArray(result.body.voices)) throw new Error(`ElevenLabs voice list failed (HTTP ${result.status || 'unknown'}).`);
    const voices = result.body.voices.map(v => ({ id: v.voice_id, name: v.name, category: v.category, labels: v.labels, verified_languages: v.verified_languages }));
    process.stdout.write(JSON.stringify({ voices, has_more: !!result.body.has_more, next_page_token: result.body.next_page_token || null }) + '\n');
    return;
  }
  if (!args['--text-file'] || !args['--voice-id'] || !args['--out']) throw new Error(usage());
  const source = path.resolve(args['--text-file']);
  const text = fs.readFileSync(source, 'utf8').replace(/^\uFEFF/, '');
  const voiceId = args['--voice-id'];
  const modelId = args['--model-id'] || 'eleven_v4';
  const request = buildSpeechRequest(text, voiceId, modelId, args['--language']);
  const files = validateOutputPaths(args['--out']);
  if (source === files.output || source === files.marker || source === files.alignment) throw new Error('Narration input and output must differ.');
  if (args['--dry-run']) {
    process.stdout.write(JSON.stringify({ valid: true, model_id: modelId, voice_id: voiceId, character_count: text.length, output: files.output, external_request: false }) + '\n');
    return;
  }
  const key = readCredential(args['--credential-stdin']);
  fs.mkdirSync(path.dirname(files.output), { recursive: true });
  const record = { status: 'submitted_or_pending', model_id: modelId, voice_id: voiceId, text_sha256: crypto.createHash('sha256').update(text).digest('hex'), created_at: new Date().toISOString() };
  fs.writeFileSync(files.marker, JSON.stringify(record, null, 2), { flag: 'wx' });
  try {
    const response = await requestJson('POST', request.requestPath, key, request.payload);
    record.http_status = response.status;
    record.request_id = response.requestId;
    if (response.status !== 200 || typeof response.body.audio_base64 !== 'string') throw new Error(`ElevenLabs speech request failed (HTTP ${response.status || 'unknown'}).`);
    const audio = Buffer.from(response.body.audio_base64, 'base64');
    if (!audio.length) throw new Error('ElevenLabs returned empty audio.');
    fs.writeFileSync(files.output, audio, { flag: 'wx' });
    fs.writeFileSync(files.alignment, JSON.stringify({ alignment: response.body.alignment || null, normalized_alignment: response.body.normalized_alignment || null }), { flag: 'wx' });
    record.status = 'succeeded';
    fs.writeFileSync(files.marker, JSON.stringify(record, null, 2));
    process.stdout.write(JSON.stringify({ status: record.status, output: files.output, alignment: files.alignment, request_record: files.marker }) + '\n');
  } catch (error) {
    record.status = 'failed_or_unknown';
    try { fs.writeFileSync(files.marker, JSON.stringify(record, null, 2)); } catch (_) { /* preserve original error */ }
    throw new Error(`${error.message} Inspect the request record and any audio before another paid request.`);
  }
}

if (require.main === module) main().catch(error => { process.stderr.write(error.message + '\n'); process.exitCode = 1; });
module.exports = { parseArgs, buildSpeechRequest, validateOutputPaths };
