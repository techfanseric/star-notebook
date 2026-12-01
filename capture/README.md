# 浏览器剪藏

使用 Karakeep 官方扩展，保存到本机正在运行的 Star Notebook。当前实例地址可用 `bin/notebook status` 查看，默认是 `http://127.0.0.1:13871`。[Chrome 商店](https://chromewebstore.google.com/detail/karakeep/kgcjekpmcjjogibpjebkhaanilehneje) · [Firefox 商店](https://addons.mozilla.org/en-US/firefox/addon/karakeep/)

1. 安装扩展并打开它。在登录页点击当前服务器地址，把 **Server address** 改为本机实例，点击 **Save**。
2. 从项目根目录运行 `bin/notebook init` 初始化个人资料库。在扩展里点击 **Use an API key instead**，使用 `.local/personal/keys.json` 中该资料库的 `writer` 登录。也可用 `.local/personal/login.json` 中的邮箱与密码登录。
3. 在网页中选中文字，点鼠标右键，在原生菜单选择 **Add to Karakeep**。扩展会把选区保存为文本书签，并在 `sourceUrl` 保存原页面链接。需要收藏整页链接时，打开该页面并点击工具栏上的 Karakeep 图标；扩展中的 **Auto-save on open** 控制是否立即保存。
4. 在本机 Karakeep 搜索框，或 `bin/notebook search '选区里的词' --mode fts` 查找收藏。想用日常语言回忆内容，可改用 `--mode hybrid`。

## 本地演示中的已验收操作

2026-12-01 在一个一次性 Chromium 配置中加载 Chrome 商店发布的 Karakeep 1.2.14，它与 Karakeep v0.35.0 源码所列扩展版本一致。通过扩展界面连接到演示实例并登录，在 GitHub 中文文档中选中“标星操作便于以后再次找到仓库或主题。”，打开原生右键菜单，点击 **Add to Karakeep**。演示账号中的书签包含 `source=extension`、`type=text`、完整选区和原网页地址。只读接口用选区片段“以后再次找到仓库”检索到了该书签。可重查演示数据：

```sh
bin/notebook --profile demo search '以后再次找到仓库' --mode fts
```

验收使用 `demo` 资料库。个人使用时请选择 `personal` 资料库的登录凭据。浏览器扩展用来采集自己选择的内容，后台的 GitHub Stars 同步独立运行。[测试网页](https://docs.github.com/zh/get-started/exploring-projects-on-github/saving-repositories-with-stars) · [上游选区和链接保存实现](https://github.com/karakeep-app/karakeep/blob/v0.35.0/apps/browser-extension/src/background/background.ts#L141-L178)
