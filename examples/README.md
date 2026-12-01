# 轻量试点

以下命令从仓库根目录执行，需先启动服务并初始化个人资料库。样例字幕、商品和内部手册由本项目撰写。示例网址仅供演示，请换成自己已有的来源。

## 字幕、评论和旧商品

```sh
bin/notebook import-srt examples/video.srt --title '示例短片' --url https://example.org/videos/demo
bin/notebook import-orders examples/orders.csv
```

字幕按约 30 秒或 800 字分组，每条字幕保留起止时间。在产品里搜“增量备份”，样例对应 00:01:02,500。YouTube 与哔哩哔哩的常用视频域名会附加段首秒数，其他播放器保留原始链接。评论可直接在浏览器中选中并剪藏。商品可用 `title,note,url,date` 四个 CSV 列名，至少提供 title。缺少网址的旧商品也可保存。再次导入相同文件将复用已有文本收藏。单次导入支持 UTF-8、2 MiB 内、最多 1000 条。

## 独立的企业文档样例

为试点另建资料库，导入有权使用的 TXT 或 Markdown。当前账号的搜索和密钥只对应它自己的资料库。

```sh
bin/notebook --profile company-demo init
bin/notebook --profile company-demo import-doc examples/company-demo.md
```

在 company-demo 资料库搜索“回滚步骤”。TXT 和 Markdown 的长段落会进一步拆分，以便给出可直接阅读的原文。如果文档有内部可访问的 HTTP 来源，可用 `--url` 保留链接。团队成员身份与权限变化仍由后续企业对接处理。

## 通勤清单

```sh
bin/notebook audio-add https://example.org/audio/sync --title '收藏同步示例' --minutes 32 --topic 技术
bin/notebook audio-add https://example.org/audio/search --title '检索示例' --minutes 25 --topic 技术
bin/notebook listen --minutes 60 --topic 技术
```

上例返回共 57 分钟的两个条目。用真实可播放页面和已知时长替换示例后，点原链接播放。listen 从已登记的音视频中选择主题匹配且总时长最接近预算的一组。时长与主题可再次用相同 URL 更新。
