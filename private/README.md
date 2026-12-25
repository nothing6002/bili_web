# 本地个人隐私数据目录（`private/`）

本目录用于集中存放运行时的个人敏感数据与本地记录，已通过根目录的 `.gitignore` 自动忽略（仅保留本说明文件）：

- `cookie.txt`：B 站登录会话 Cookie（含 `SESSDATA`、`bili_jct` 等凭证）
- `auth_state.json`：扫码登录保存的 `refresh_token` 及自动续期记录
- `user_data.json`：个人已看记录、本地稍后再看、屏蔽关键词、屏蔽 UP 主、最小时长豁免标签及界面偏好

> 如需将数据存放到其他安全目录，可通过环境变量 `BILIFEED_DATA_DIR` 指定自定义路径。
