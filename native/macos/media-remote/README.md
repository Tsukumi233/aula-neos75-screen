# MediaRemoteAdapter（随包组件，BSD-3-Clause）

macOS 15.4 起 `mediaremoted` 只回答 Apple 签名宿主进程的调用，`/usr/bin/perl` 就是这样一个宿主。
本目录是 [ungive/mediaremote-adapter](https://github.com/ungive/mediaremote-adapter) `v0.9.1`
的源码副本（保留上游文件头与 `LICENSE`），由 `tools/build_media_remote.py` 用 Xcode 命令行工具
直接编译成 `MediaRemoteAdapter.framework`、`mediaremote-adapter.pl` 与自检用的
`MediaRemoteAdapterTestClient`，产物落在 `native/macos/build/media-remote/`。

它不会链接进 `Neos75Helper`：只有 `media-watch` 启动的 `/usr/bin/perl` 进程会加载这个 framework。
应用按需把产物复制到 `~/Library/Application Support/neos75screen/media-remote/`，在「应用设置 →
macOS 系统权限 → 系统媒体信息」启用或卸载；未启用时媒体源仍是 Apple Music / Spotify 的 Apple Events。

升级上游时同时更新 `VERSION`（构建脚本读它写 Info.plist 与产物版本）。
