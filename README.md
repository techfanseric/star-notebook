# Star Notebook

本地运行的个人收藏助手。Karakeep 负责网页剪藏、收藏管理和搜索。Star Notebook 同步 GitHub Stars，跟踪指定仓库的 Release 与 README，并将带出处的更新摘要写回 Karakeep。中文语义检索使用本地多语言 E5 模型。

## 组件关系

Karakeep 是本项目的主界面、收藏数据库和搜索入口。Star Notebook 只负责后台同步、中文召回和摘要写入，写入后的 Stars、网页和更新摘要都在 Karakeep 原生 Dashboard 中使用。13871 端口由一个本机网关转发给 Karakeep，并只增强原生搜索请求。原生搜索框提交自然语言问题时，网关会在搜索结果顶部临时显示 Magpie 回答，不会创建问题书签或答案书签。

## 在这台 Mac 上开始

**先看看效果。** 直接打开 Karakeep 原生页面，演示账号里的 Stars、网页剪藏和项目摘要都在原生书签流中。[打开 Karakeep](http://127.0.0.1:13871/dashboard/bookmarks)

**用自己的收藏。** 打开访达，按 ⇧⌘H 进入个人主目录，在 `star-notebook` 文件夹双击「打开我的收藏.app」。它会直接打开 Karakeep 原生 Dashboard。首次打开时，用 `.local/personal/login.json` 中的邮箱和密码登录一次，之后由浏览器保持登录。[打开 Karakeep](http://127.0.0.1:13871/dashboard/bookmarks)

- GitHub Stars 由后台同步到 Karakeep 原生书签流，公开 Stars 每小时更新。
- 网页用 Karakeep 官方浏览器扩展或原生新书签框保存，之后直接用顶部搜索。
- 项目发行和 README 变化会写入一条可搜索的 Karakeep 摘要书签，打开即可查看原文链接。
- 在 Karakeep 顶部搜索框选择 **Hybrid**，直接输入中文自然语言问题。结果顶部会显示答案、推荐仓库和 GitHub 原始链接，普通 Stars 仍按 Karakeep 原生结果排列。

13872 端口的中文检索与 Magpie 试验页仍保留为辅助入口。它不替代 Karakeep，也不承载收藏数据。

## 安装和命令行入口

本次部署的演示数据已经就绪。新电脑需要 Docker Compose、Python 3.12 以上。连接 AI 客户端时还需 Node.js 22 以上及 npm。第一次启动需要联网下载镜像和模型，模型与分词器合计约 135 MB。已在 macOS arm64 与 Docker Desktop 验证。

```sh
cd ~/star-notebook
bin/start
bin/demo
```

`bin/demo` 只用于生成公开演示样本。默认的 `personal` 资料库存自己的内容。个人账号的邮箱和密码保存在 `.local/personal/login.json`，演示账号在 `.local/demo/login.json`。[Karakeep 原生管理界面](http://127.0.0.1:13871/dashboard/bookmarks)

## 同步自己的 Stars

将 `YOUR_GITHUB_LOGIN` 换成自己的 GitHub 用户名。首次同步读取所有分页，后续会使用每页的 ETag，保留仓库数值 ID 与书签 ID 的对应关系。同步进度和个人笔记独立保存。

```sh
bin/notebook sync YOUR_GITHUB_LOGIN
bin/notebook status
```

成功的 `sync` 会登记每小时同步。`sync YOUR_GITHUB_LOGIN --once` 只运行本次，`unschedule YOUR_GITHUB_LOGIN` 停止此账号的自动同步。公开 Stars 支持匿名访问。加 `--public` 可在已配置令牌的资料库中显式选择匿名访问。授权自己的私有资源时，用 `bin/notebook set-token` 隐藏输入 GitHub 只读令牌，再同步令牌所属用户。凭据保存到当前资料库的 `.local` 目录。单次任务也可设置 `GITHUB_TOKEN` 并使用 `--once`。令牌需要读取 Stars 及希望读取的仓库内容的权限。[GitHub Stars 接口](https://docs.github.com/en/rest/activity/starring#list-repositories-starred-by-the-authenticated-user)

取消 Star 会更新本地关注状态并保留书签。仓库改名会修正已有书签的 URL。遇到无法访问的仓库，记录保留为待核实。用户若在收藏库中手动删除一个仍加星的仓库，下次同步将重新建立链接。之前手写的笔记需要从备份恢复。

## 剪藏与检索

在浏览器安装 Karakeep 官方扩展，将服务器设为本机地址。选中文字，右键选择 **Add to Karakeep**，稍后可按段落里的词搜回原文和原网页链接。点击扩展图标可以收藏整页。服务端抓取使用独立 Chromium，登录可见页面可使用浏览器选区保留当时看到的文字。[扩展配置和实测步骤](capture/README.md)

程序化保存和检索也可通过 CLI 完成。

```sh
bin/notebook clip https://sqlite.org/backup.html --title 'SQLite 在线备份'
bin/notebook search '数据库备份' --mode hybrid --limit 10
bin/notebook read BOOKMARK_ID
```

`fts` 用于原句、项目名或标识符，`semantic` 用本地向量找含义接近的资料，`hybrid` 合并两种结果。`read` 返回的 `nextCursor` 可传给 `read BOOKMARK_ID --cursor CURSOR`。索引异步更新。当前语义模型最多编码每条记录的前 512 个词元，长文章可另存关键选区。宽泛问题可能把相似或无关条目排在前面，回答时应核对返回的原文和链接。[E5 模型](https://huggingface.co/intfloat/multilingual-e5-small)

## 关注项目与更新摘要

```sh
bin/notebook watch karakeep-app/karakeep --history
bin/notebook refresh
bin/notebook digest
bin/notebook digest --mark-read --limit 5
```

`watch` 建立基线。首次加 `--history` 会收录最近三条正式发行，默认从当前状态开始。`unwatch OWNER/REPO` 停止追踪并保留历史。服务运行期间后台每小时轮询已关注项目。手动 `refresh` 可以立即刷新。变更摘要包含发行说明摘录、主题提示或 README 增删片段，并附原文链接。摘要在本地生成，英文发行说明的摘录保留英语。两次轮询之间发生又撤回的 README 编辑无法从两个快照中还原。

Karakeep 网页和官方 MCP 都能搜索 **关注项目更新摘要 · Star Notebook**。同一条书签更新最近 50 条变更，历史与已读状态另存 SQLite。后台发生限流或其他错误后可用 `bin/notebook status` 查看。恢复网络后运行 `refresh` 或等待下一轮。

## 用 Magpie 问收藏或读更新

打开这台 Mac 上的 Magpie。在 Karakeep 顶部搜索框选择 **Hybrid**，输入“哪个项目可以自动生成 Git 提交说明？”或“哪个项目可以把录音转成带逐词时间戳的文字？”。Star Notebook 会把问题交给 Magpie，并把答案作为原生搜索结果顶部的一张临时文本卡片显示。它不会写入收藏库，也不会污染 Home、Tags 或 Archive。

普通搜索使用本地 E5 索引。点击生成时，收藏助手会把问题和当前收藏库中最多四条相关标题、摘录交给选中的模型。选择云端模型时，这些内容会经 Magpie 发送给相应的服务商。项目每小时的同步继续使用本地摘录。

本机默认使用 Magpie 网关端口 3425。使用自定义端口时，在仓库的 `.env` 设置 `MAGPIE_PORT` 后运行 `docker compose up -d guide`。用量在 Magpie 中归在 `star-notebook` 名下。[Magpie 官方接入文档](https://usemagpie.ai/docs/integrate)

## AI 客户端

在支持 stdio MCP 的客户端里添加以下命令，使用仓库的绝对路径。

```text
/path/to/star-notebook/bin/mcp
```

默认使用 `personal` 的只读凭据。指定环境变量 `NOTEBOOK_PROFILE=demo` 后即可从 AI 客户端查询演示库。可先通过 `search-bookmarks` 选择 `hybrid` 搜索，再调用 `get-bookmark-content` 查阅原文。MCP 程序及依赖由 `bin/mcp-prepare` 按锁文件安装在仓库内，启动时从本地读取。向量检索与索引在本机完成。连接云端 AI 客户端时，客户端选择读取的片段会进入其模型上下文。

## 轻量试点

字幕导入保留时间点，商品 CSV 导入已有标题、备注和链接，通勤清单按已知时长筛选。独立的企业试点账号可以导入获准使用的 TXT 或 Markdown，并与个人账号隔离。样例与操作命令见 [试点指南](examples/README.md)。

## 运行、维护与数据位置

- `docker compose ps` 查看七个服务。`docker compose stop` 暂停，`bin/start` 恢复。后台任务需要 Docker 正在运行。快捷入口和 Karakeep 管理界面均绑定本机 `127.0.0.1`。
- `.env` 保存本地监听端口和服务密钥，`.local/<profile>/` 保存登录信息、API 密钥、SQLite 同步状态及最近一次后台结果。Karakeep 正文、附件及搜索索引位于 Compose 的 `data` 和 `index` 命名卷中。备份时停止相关服务，同时保留这两个卷、`.local/` 和 `.env`。
- Git 跟踪源码、配置、依赖锁与测试。模型文件、个人数据、密钥、第三方 npm 安装目录均已忽略。更换模型或向量维数需要重建向量索引。
- 在仓库根目录运行 `python3 -m unittest discover -s tests -v` 做针对性回归，`bin/model-check` 核对本地模型服务、鉴权和跨语种排序。Hugging Face 下载受限时可以先运行 `bin/model-prepare --source modelscope`，文件会按同一 SHA-256 校验。

本期基于 Karakeep 0.35.0、官方 MCP 0.35.0、Meilisearch 1.55.0 与 INT8 multilingual-e5-small。[Karakeep 许可证](https://github.com/karakeep-app/karakeep/blob/v0.35.0/LICENSE) · [官方 MCP](https://docs.karakeep.com/integrations/mcp/) · [量化权重](https://huggingface.co/Xenova/multilingual-e5-small)
