# 本地中文与跨语种检索

Karakeep 的索引任务和查询进程通过 Compose 内网访问 E5。模型在 CPU 上生成 384 维向量，向量由 Karakeep 交给 Meilisearch。首次准备权重和构建镜像需要网络，后续推理在本机运行。

在仓库根目录运行 `bin/model-prepare`。约 135 MB 的模型和分词器保存在 `embedding/model/` 中，准备和加载时均校验文件长度与 SHA-256。使用已有权重可运行 `bin/model-prepare --from /path/to/model`。访问 Hugging Face 受限时可以使用 `bin/model-prepare --source modelscope`，两个来源使用相同文件摘要。准备脚本支持 Python 3.9 以上。

部署后运行 `bin/model-check`。检查会实际编码中文查询、英文剪藏和英文链接，比较排序，并验证无密钥的推理请求会被拒绝。个人使用的完整检索通过 Karakeep 的 `search-bookmarks` MCP 工具或 `/api/v1/bookmarks/search` 接口，查询时将策略设为 `hybrid` 或 `semantic`。新收藏的向量索引由后台任务异步生成。

本服务以 `/v1/embeddings` 接收 Karakeep 0.35.0 的 OpenAI 兼容请求。上游请求体共用 `input` 字段，因此适配器识别该版本文档字段的开头（可选 Title、紧接 Type: link/text/asset）以设置 E5 的 passage 前缀，其余内容使用 query 前缀。上游版本升级后需复核字段布局。E5 按 512 个词元截断单条输入，Karakeep 首版使用每条收藏一条向量。对较长的内容，可把关心的段落单独剪藏，并使用关键词搜索原文。

[原始多语言 E5 模型和 MIT 许可证](https://huggingface.co/intfloat/multilingual-e5-small) · [量化权重、版本来源和文件校验](https://huggingface.co/Xenova/multilingual-e5-small/blob/761b726dd34fb83930e26aab4e9ac3899aa1fa78/onnx/model_int8.onnx) · [Karakeep 索引字段](https://github.com/karakeep-app/karakeep/blob/v0.35.0/apps/workers/workers/embeddingsWorker.ts)
