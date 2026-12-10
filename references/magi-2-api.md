# Sand AI 官方 MAGI-2 生成

Windows 默认运行 [Invoke-Magi2.ps1](../scripts/Invoke-Magi2.ps1)。例如在技能目录执行以下命令。

    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Invoke-Magi2.ps1 validate native .\request.json

将后续命令表中的子命令和路径接到该入口即可。安装的口令版已经为当前 Windows 用户导入 DPAPI 凭证，运行时由这个包装脚本只向 Python 子进程注入密钥。需要在本机更新密钥时，打开 [Set-Magi2Key.ps1](../scripts/Set-Magi2Key.ps1)。如果环境里已明确配置 SAND_API_KEY，包装脚本优先使用它。


广告审稿由 [审稿流程](prompt-review.md) 负责。执行用 `scripts/magi2_sand.py`，仅依赖 Python 标准库。Windows 如没有可用的 `python` 命令，可使用 `$env:USERPROFILE/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe`。联网命令读取当前进程的 `SAND_API_KEY`，使用有 `magi-2` 权限的 Sand 组织密钥，通过本机受控的凭证配置注入进程。提示词、请求文件、任务记录与用户可见输出均不存放密钥。

## Windows 凭证检查和终端交接

在实际执行上传、提交或恢复的环境运行以下命令。从技能目录执行，其他目录使用脚本的绝对路径。

    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Invoke-Magi2.ps1 credential-status

结果只包含状态、凭证来源和 PowerShell 语言模式。`ready` 表示当前进程可读取本地凭证或已有格式有效的环境变量，Sand 权限及任务状态由实际接口响应确认。`blocked_language_mode` 表示该环境无法通过本机 DPAPI 读取凭证。`missing` 表示当前账户没有本地凭证。`unreadable` 表示读取失败，先比较 Codex 和授权桌面终端的结果，再判断是否需要重新安装或设置凭证。

需要交接到桌面终端时，沿用已确认的请求、素材顺序和唯一的任务目录，通过同一个 `Invoke-Magi2.ps1` 执行。收到任务 ID 后以最新终端记录为准。已有 `state.json` 时执行 `resume`；只剩 ID 时，核对原接口后用 `recover` 将其关联到原任务目录，目录已丢失则新建一个专用恢复目录。手动终端关闭、短时断网或返回 `processing` 时继续查同一 ID。处理中的任务不重新上传或提交。只有查询成功且已取得实际成片文件时才报告已下载。

## 选择接口与参数

| 场景 | 适配器模式 | Sand 接口 |
| --- | --- | --- |
| 单条样片、纯文字或通用图／视频／音频参考 | `native` | `POST /v2/generations` |
| 锁定首帧或首尾帧 | `ark` | `POST /compatible/ark/api/v3/contents/generations/tasks` |
| 已确认的多条独立任务，允许离线排队 | `batch` | `POST /v2/batches` |

三种模式共用 Sand 官方主机 `https://api.sand.ai`。导演使用 `model=magi-2`、4–30 秒的整数时长、1080p 和 6 种画幅 `21:9`、`16:9`、`4:3`、`1:1`、`3:4`、`9:16`。正常有声方案使用原生音轨，显式设置 `generateAudio`（Ark 为 `generate_audio`）。已审稿提示词默认关闭增强，原生为 `enhancePrompt: false`，Ark 为 `enhance_prompt: false`。原生每条需要一段非空提示词，最多 15,000 个 Unicode 码点；广告首尾帧任务也附完整审稿文字。画幅字段原生为 `aspectRatio`，Ark 为 `ratio`。请求省略 `watermark`，Ark 也省略 `draft` 和 `callback_url`。公开规格以 [创建任务](https://platform.sand.ai/docs/create-generation/)、[Ark 兼容接口](https://platform.sand.ai/docs/ark-generations/) 和 [模型指南](https://sand.ai/resource/magi-2-prompt-guide/) 为准。

确认前可在工作目录离线准备 JSON。原生请求形状如下，实际提交时使用获确认的完整提示词及素材。

```json
{
  "model": "magi-2",
  "parts": [
    {"type": "text", "text": "此处填入完整审稿提示词"},
    {"type": "reference_image", "image": {"assetId": "101"}}
  ],
  "duration": 15,
  "aspectRatio": "9:16",
  "resolution": "1080p",
  "generateAudio": true,
  "enhancePrompt": false
}
```

本地文件先经 `upload FILE` 提交给 Sand 资产接口。上传返回的数字 ID 要按原值转为十进制字符串。原生媒体对象的 `assetId` 与 `url` 二选一。Ark 媒体使用 `asset://<素材 ID>`，首帧示例元素为 `{"type":"image_url","role":"first_frame","image_url":{"url":"asset://101"}}`，文本元素放在 `content` 中。首帧模式可配一张尾帧；这一模式的同一请求只允许帧图与文本。普通参考保持审稿顺序，在提示词用清楚的素材编号和用途对应真实文件。素材链接需要 Sand 无额外鉴权即可拉取。API 的 `parts` 顺序建立素材关联，网页 Playground 的素材选择动作不适用到原生调用。 [素材规范](https://platform.sand.ai/docs/upload-asset/) · [Ark 素材角色](https://platform.sand.ai/docs/ark-generations/)

单条任务可用最多 10 张图、5 段视频和 5 段音频。视频与独立音频各自单段 2–30 秒、同类累计不超过 30 秒。上传前按官方规定检查格式、编码、文件大小、时长和图片尺寸。离线校验可使用已知的素材 ID 或拟用的文件清单准备，实际 ID 由获确认素材的上传响应填入。

## 执行与恢复

下列子命令接在 `python <技能目录>/scripts/magi2_sand.py` 后。所有路径按当前 shell 的规则引用。

| 操作 | 子命令 |
| --- | --- |
| 本地验证请求 | `validate MODE INPUT` |
| 本地生成可核对的请求及任务记录 | `prepare MODE INPUT JOB_DIR` |
| 上传获确认的本地参考素材 | `upload FILE` |
| 提交获确认的请求 | `submit MODE INPUT JOB_DIR` |
| 绑定已核实的原任务 ID 以恢复 | `attach MODE ID JOB_DIR` |
| 查原任务一次 | `status JOB_DIR` |
| 继续轮询并下载 | `resume JOB_DIR --wait-seconds 300` |
| 按已核实的原接口和任务 ID 继续轮询并下载 | `recover MODE ID JOB_DIR --wait-seconds 300` |
| 下载原任务可用成片 | `download JOB_DIR` |
| 读取原 Batch 的结果清单 | `result JOB_DIR` |

`MODE` 为 `native`、`ark` 或 `batch`。批次的 `prepare` 和 `submit` 可设同一 `--completion-window`，接受 `1h`–`168h`，缺省为 `72h`。每条独立任务或批次使用一个稳定的 `JOB_DIR`；任务记录里的原接口、ID 与对应请求用于续查。单条创建无幂等保证，超时或返回不明时先找原 ID，原生错误中若有 `details.generation_id` 按该 ID 查询。单条已有 ID 时约每 10 秒查询一次，达到本轮等待上限后仍用原目录续查。成功下载链接通常为 1 小时；失效时重新查询原 ID 获取新链接。默认组织同时运行 5 个单条任务，创建和查询各 20 次／分钟；多任务轮询应错开。 [查询成片](https://platform.sand.ai/docs/get-generation/) · [限流与重试](https://platform.sand.ai/docs/limits/)

批次需组织开通权限。输入为 UTF-8 JSONL，每行一个 `{"custom_id":"ad-v1","body":{…}}`，`body` 使用原生请求格式。用唯一 `custom_id` 对应稿件、素材和审稿版本。平台按派发条目计费并离线调度。上传前保存批次的 `Idempotency-Key`，回包丢失后继续用同一目录、同一输入和同一处理窗口恢复提交。用 `status` 或 `resume` 每 30–60 秒查进度，`result` 可在进行中读取快照，`finished` 后获取完整清单。按 `custom_id` 而非结果行号登记状态和文件。到期或部分失败时保留成功结果，获授权后才把可重试失败项放进新批次。成片链接过期且资产仍可交付时，通过结果里的 `task_id` 向原生查询接口刷新。 [离线批次](https://platform.sand.ai/docs/batches/)

将下载的原片和最终导出按 [验收流程](quality-assurance.md) 检查。按任务目录保留审稿版本、实际参数、素材顺序、任务或批次 ID 和逐条验片结论。
