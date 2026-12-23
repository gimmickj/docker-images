# Docker Images

将 `images.txt` 中的公共镜像同步到华为云 SWR `swr.cn-east-3.myhuaweicloud.com/ymjake`，自动打 `<tag>-sha<digest12>` 不可变 tag 并按该 tag 幂等跳过。

## 用法

每行一条：`<上游镜像:tag> [SWR仓库名]`，例如 `library/nginx:1.27.5 nginx`。修改并 push `images.txt` 即触发同步；也支持每天定时和手动触发。

## 配置

- Secrets：`SWR_USERNAME`、`SWR_PASSWORD`（华为云 SWR 长期登录指令）
- Variables（可选）：`SWR_REGISTRY`、`SWR_ORG`、`SYNC_ARCH`（默认 `amd64`）
