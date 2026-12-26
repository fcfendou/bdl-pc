# 妖怪手机（超凡巴迪龙）· PC 单机版 — 发布说明

> 游戏免费 · 禁倒卖 · 请勿付费购买
> 作者 QQ：1196350641
> 官方仓库：<https://github.com/fcfendou/bdl-pc>
> 官方下载：<https://github.com/fcfendou/bdl-pc/releases>

## v1.0（客户端版本 20261226-6）

首个公开的开源 PC 单机版发布。

### 游戏与修复

- 完整离线单机：自带 Python 3.12 嵌入式运行时、Flash Player 32 投影器、本地 HTTP(8081) /
  游戏(9339) / Policy(843) 服务端与全部游戏素材，无需安装、无需联网。
- 原版电脑端 960×560 画面，自动登录进入学校场景；保留原登录页与备注服务器列表。
- 修复扫描无建模：补齐/恢复 `data/battleres` 与相关客户端资源。
- 修复进入战斗白屏、无按钮、卡死与闪退：恢复 `battleres` 全套资源，统一使用 `battle2_ui.swf`。
- 所有战斗统一使用排位赛背景 `BG_Arena.pkg`：服务端按客户端请求的 `BG_<name>.pkg` 动态重打包返回，
  不改客户端即可让全部战斗显示排位赛背景。
- 修复窗口无法完整显示游戏内容：DPI 感知窗口尺寸 + Flash「查看 → 显示全部」，任意系统缩放下不裁切。
- 新增 F11 全屏放大 / 还原窗口快捷键（无边框、12:7 等比居中、全局热键）。
- 存档持久化到 `%LOCALAPPDATA%\MonsterPhonePC\data`，版本升级同步静态资源但保留玩家存档。
- 新增作者与反倒卖署名：控制台横幅、窗口标题、exe 元数据、登录服务器备注服、说明文档、LICENSE。

### 版权保护与反倒卖

- 新增《免费开源与反倒卖许可协议 v1.0》（LICENSE）：禁止倒卖、付费下载、付费群、付费网盘、
  商业利用、盈利私服、删除署名、冒充原创及规避技术措施；衍生物必须相同许可共享。
- 启动器 `play_pc.py` 新增作者声明/协议校验：LICENSE 或说明文件缺失、被篡改时阻止启动并提示官方仓库。
- 公布官方文件 SHA-256，唯一官方免费渠道为 GitHub Releases；发现倒卖可向作者 QQ 1196350641 举报。

### 下载

| 文件 | 说明 |
| --- | --- |
| `MonsterPhone-PC.exe` | 单文件完整版（约 264 MiB，即 `妖怪手机-PC单机版.exe`），首次启动自动解压到 `%LOCALAPPDATA%\MonsterPhonePC\app`，双击即玩 |
| `MonsterPhone-PC.zip` | 免解压目录版（约 264 MiB，即 `妖怪手机-PC单机版.zip`），解压后双击 `启动妖怪手机.bat` |
| `SHA256SUMS.txt` | 官方文件 SHA-256 校验值 |

SHA-256：

```text
ef76ce00dfe147965f01ae6c79a8391f3d7f1b19c35d5a34e460a5a5a9d9a275  *MonsterPhone-PC.exe
e4881a8d06be2802518cdef7e01b3929aac30ca2b8fbf4055990e94330230df1  *MonsterPhone-PC.zip
```

> GitHub Releases 附件名不支持中文，附件以 `MonsterPhone-PC.exe` / `MonsterPhone-PC.zip` 命名，下载后可自行改回中文名。

**游戏免费 · 禁倒卖 · 请勿付费购买**
