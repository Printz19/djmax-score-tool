# DJMAX RESPECT V 成绩工具

适用于 Windows x64 的个人成绩档案。支持 4B、5B、6B、8B，分别保存 BASIC 70 和 NEW 30，计算两榜合计，并可导出带封面、头像和昵称的单键位 TOP 100 或全键位 TOP 10 图片。

作者 **Printz**，开发过程有 ChatGPT 协助。

## 开始使用

1. 在 GitHub 仓库的 **Releases** 页面下载带 `Windows-x64.zip` 后缀的发行包，解压整个文件夹后双击 `DJMAX-Score-Tool.exe`。
2. 首次使用时，点击主页提示中的「同步曲库」。之后可从「档案工具 → 同步曲库」更新。
3. 点击「导入截图」，也可将 PNG 或 JPG 拖进窗口，或按 Ctrl+V 粘贴剪贴板截图。核对预览，点击复选框选择要保存的成绩。

支持 16:9 游戏截图中的 DJ POWER TOP 100 整页、结算页，以及普通曲库或游戏收藏页当前选中的谱面。建议使用英文界面。若自动分辨截图类型失败，可在预览窗口指定类型重试。识别在本机运行，窗口底部显示进度。曲目关联不确定时，用「关联曲库」选择候选项或手动搜索。

## 收藏与图片导出

- 切换到「收藏」后单独导入。预览默认勾选，点击可取消。同一键型可收藏十张谱面。超过容量时，可以取消勾选部分新谱面，或移除已有收藏以腾出足够位置。重复导入同一谱面时保留较好的成绩。
- 在收藏页选中谱面，用右侧的「上移」或「下移」调整顺序。也可以点「按 DJ POWER 排序」，将当前键位的收藏从高到低排列，同分保持原顺序。顺序即时保存，可在「档案工具」撤销。单键位 TOP 100 沿用收藏页的顺序。
- 点击主页右上角的头像或昵称可以编辑玩家资料。点「导出图片」选择单键位 TOP 100 或全键位 TOP 10。
- 两种图片每行最多五首，显示曲名、作者、封面、难度、分数和单谱 DJ POWER。单键位 TOP 100 按实际条数绘制 BASIC 70、NEW 30 和收藏。勾选「显示 BASIC / NEW 的全部空位」可为两榜补齐空卡片。
- 全键位 TOP 10 按 4B、5B、6B、8B 分区。每区的大字按主页偏好显示该键位完整的 DJ POWER 总分，歌曲卡片展示其中的前十张谱面。未录入的键位显示「暂无成绩」。
- 默认文件名用下划线分隔，例如 `Printz_6B_TOP100.png` 和 `Printz_AllModes_TOP10.png`。未设置昵称时使用 `DJMAX`，保存时仍可修改名称。
- 可选择自定义背景，强度从 0.0 到 1.0，每档间隔 0.1。封面获取、排版和保存均会报告进度。

## DJ POWER

原始合计将每张入榜谱面的 DJ POWER 截到三位小数，再相加并以四位小数显示。单谱保留四位小数。缺少当前等级的游戏实测时，工具使用分段估算并以 `≈` 标记对应的单谱和原始合计。冲榜门槛中的目标准度也为估算值。 [官方开发者说明](https://store.steampowered.com/news/posts/?appids=960170&enddate=1714629574&feed=steam_community_announcements) · [高准度实测](https://note.com/mana_shikit/n/nacd21ebd48b9)

换算后 DJ POWER 以当前键型的 BASIC + NEW 原始合计乘以 `10000 ÷ 理论上限`，再向下取到四位小数。理论上限随同步曲库更新，与个人已拥有的 DLC 和已入档条数无关。 [V-ARCHIVE 理论谱面列表](https://v-archive.net/djpower/4) · [CONVERT 说明](https://w.atwiki.jp/djmaxinfo/pages/190.html)

主页的「换算后」和「原始」均显示当前键型的 BASIC + NEW 合计。主要显示原始时，等式按「BASIC 小计 + NEW 小计 = 原始合计」排列。主要显示换算后时，大字显示「数值 · 段位」，下方小字以原始合计开头。新档案默认显示「换算后」，已有档案沿用保存的偏好。两种导出图片都沿用主页的显示方式。收藏单独存放。

## 本地数据与设置

- 成绩、收藏和设置存放于 `%LOCALAPPDATA%\DJMAX Power`，升级时沿用原档案。可备份为 JSON、导出 CSV，或按键型和分类清除成绩。
- 「档案工具 → 界面配色」支持独立设置背景色与四个键型的强调色。单谱 DJ POWER 有独立的分段配色，光晕从 80 分起随分数增强。
- 曲库、DLC 和封面通过 V-ARCHIVE 获取并缓存于本机。程序访问曲库与封面时只请求公开数据。截图、成绩、头像和昵称由程序保存在本机。 [V-ARCHIVE Open API 与使用政策](https://github.com/djmax-in/openapi/wiki)

## 许可与鸣谢

项目源码采用 [MIT 许可证](LICENSE)。发行包内的第三方组件和模型适用各自的许可，声明位于 `_internal\licenses`。

本项目是独立的玩家工具。DJMAX RESPECT V 的名称和游戏素材归 NEOWIZ 及相应权利方所有。发行包中的应用会在使用时请求曲库数据和封面。Windows 版调用系统安装的 Microsoft YaHei / Microsoft YaHei UI，图片导出为栅格 PNG。 [V-ARCHIVE](https://v-archive.net/info/manual/api) · [微软 Windows 字体再分发说明](https://learn.microsoft.com/typography/fonts/font-faq)

## 从源码运行与打包

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

使用 Windows x64 的 Python 3.12 构建便携版。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller==6.22.3
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm DJMAX-Score-Tool.spec
Compress-Archive -Path .\dist\DJMAX-Score-Tool -DestinationPath .\dist\DJMAX-Score-Tool-Windows-x64.zip
```
