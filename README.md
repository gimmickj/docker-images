# Docker Images

修改并 push `images.txt` 即触发同步到华为云 SWR `swr.cn-east-3.myhuaweicloud.com/ymjake`，并额外打 `<tag>-sha<digest12>` 不可变 tag；已同步的直接跳过。

格式：`<上游镜像:tag> [SWR仓库名] [目标tag]`

Secrets：`SWR_USERNAME`、`SWR_PASSWORD`（华为云 SWR 长期登录指令）。
