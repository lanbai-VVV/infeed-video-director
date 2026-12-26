# 信息流广告视频导演 2.1.0

Codex 技能，用于信息流广告策划、提示词审稿、Sand AI MAGI-2 生成与成片验收。技能入口是 [SKILL.md](SKILL.md)。

## 短视频创作

[短视频导演流程](references/short-video-direction.md) 覆盖十类视觉吸引点、人物表现、前三秒和后续留存。开场可自由设计时，先在内部比较三种思路，默认只交付推荐方案。把产品作用、最容易划走的一段和结尾回应写进现有审稿与验片流程。保留指定的演员、开场和台词，不增加生成次数。

例如「用 $infeed-video-director 策划一条 30 秒的寻物器广告。以婚宴为背景，单镜头，克制幽默。先给我一个推荐方案，不生成视频。」

## Windows 安装

1. 获取仓库源码并完整解压。电脑需要 Python 3，Codex 自带的 Python 也受支持。
2. 用平时打开 Codex 的 Windows 账户双击 `Install.cmd`。安装程序会备份旧版技能。
3. 退出并重新打开 Codex，在新聊天里使用 `infeed-video-director`。

已在当前 Windows 账户保存的 Sand 凭证可以继续使用。首次配置 Sand 时，使用获授权的 API Key，通过 `scripts\Set-Magi2Key.ps1` 的本地窗口保存。

## Windows 凭证与任务恢复

在实际执行任务的环境运行 `Invoke-Magi2.ps1 credential-status` 检查本地凭证。已有任务目录可用 `resume` 继续查询。只有任务 ID 时可用 `recover` 按原接口恢复。详见 [MAGI-2 执行流程](references/magi-2-api.md#windows-凭证检查和终端交接)。
