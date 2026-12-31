# 极客厅 ZLiving 0.2.2 · 桌面预览版

源码仅供研发预览，尚未发布可安装制品。**尚未通过新机实测。** 操作在极空间的 Linux 账号下进行，电视只是显示器。只在机主授权、有独立恢复通道且完成备份的测试机操作。不需要在电视上安装应用。

## 先核对，再预演

从可信渠道拿到 ZIP 和独立的 SHA-256，核对后解压至本人独占的目录。在已有本机 X11 权限的普通账号下进入含 zliving.py 的目录。不要使用 sudo，不要为试开去停用原厂服务或修改授权。确认没有其他自制桌面正在运行。

```sh
python3 -IB zliving.py
```

默认只读。报告列出检查结果、拟装文件摘要、目标和必要的备份路径。退出码非零即停止。主目录必须属于当前用户、不可由组或其他人写入，文件系统需支持目录锁、硬链接和同目录原子替换。主目录不合规、出现未知文件或受管包损坏时，不覆盖、不删除。

- 只接受 Linux x86_64、DMI 产品名或设备树 model 明确匹配 Z4Pro+、唯一活动输出为 HDMI 1920×1080。机型字段是否能识别仍待实测。未知不代表硬件一定不支持。不要手改机型或伪造 DISPLAY。
- 需 Python 3.9+、xrandr、GTK 3 / PyGObject、GdkPixbuf、系统 Python 隔离模式能导入的 lunar_python 或下方离线包。原型使用 lunar-python 1.5.0。不联网下载，不带第三方依赖，不读取源码目录的 vendor。X11 必须是本地会话。
- 检查 /var/lib/hdmi-tv、/usr/local/lib/hdmi-player 及 /etc/systemd/system 下 hdmi-tv.service、hdmi-player.socket、hdmi-player@.service。已有部署或无法确认时停止。未探测自定义路径。未验证固件版本、刷新率、音频和完整模式组件。
- 不写系统服务、显示参数、网络或原厂配置。桌面源码只包含 desktop.py、lunar.py、monthview.py、weather.py，可另附已核对的农历库。预览不请求天气、不启动浏览器或播放器。无品牌图标或壁纸。

## 离线农历库

系统没有 lunar_python 时，可选用本人有权使用、来源已审核的源码 ZIP。不要把未知代码的自算摘要当作可信凭据。下方 SHA256 需替换为独立可信来源的完整摘要，不要将家用依赖上传仓库。仅第一行可直接在 Mac 上检查；第二行是在符合条件的极空间上预演。

```sh
python3 -IB zliving.py check-calendar lunar150.zip SHA256
python3 -IB zliving.py install --calendar-zip lunar150.zip SHA256
```

不超过 4 MiB，展开不超过 16 MiB，最多 1024 项。接受根目录 lunar_python 下的 Python 源码与目录，须含包及 util 子包的 __init__.py。另可保留根目录的一份 LICENSE（普通文件，非空 UTF-8 纯文本，最多 64 KiB），不编译许可文本，不改写原包。拒绝越界、重复、符号链接、加密和其他文件。静态检查不导入、不安装，不证明接口兼容或代码可信；试开时会运行该代码。

首次确认安装需在带参数的预演命令末尾追加 `--apply`。本机私有预览包会包含该 ZIP，后续升级默认沿用，恢复时以所选备份为准。未带依赖的旧预览包仍需系统库。缺少硬件型号或已有部署时，补齐农历库也不会解除这些限制。

## 确认安装及试开

预演通过、核对授权和路径后，第一行写入，第二行单独试开。每条命令都在解压目录执行，保留该目录供之后管理。

```sh
python3 -IB zliving.py install --apply
python3 -IB zliving.py preview
```

安装只创建当前用户的 ~/.zliving-preview.zip（0600），内含 manifest.json 及逐文件 SHA-256。同内容重复执行不写入。试开会重新预检，在临时目录解包，约 60 秒退出，点击底部入口也能退出。结束后自动清理临时目录。此时不会自启或持续替换桌面。

## 升级、卸载和恢复

更新时用新包重新预演，再执行安装。变更前，旧预览包完整保留为 ~/.zliving-backup-原包64位摘要.zip，已存在相同备份则复用。备份失败即停止；替换采用同目录原子操作。首次安装没有旧包，不生成空备份。没有系统配置改动，因此这不是原厂系统备份，也不能用于恢复家用版。

先退出预览。卸载只移除受管的当前包，保留备份；即使电视断开也可卸载。依次执行，第一行只预演，第二行确认，第三行列出备份。

```sh
python3 -IB zliving.py uninstall
python3 -IB zliving.py uninstall --apply
python3 -IB zliving.py status
```

恢复时，将下方两处 SHA256 换成 status 列出的同一条完整摘要。核对预演后再执行第二行；若已安装其他版本，会先备份它。恢复也需要通过设备预检。

```sh
python3 -IB zliving.py restore SHA256
python3 -IB zliving.py restore SHA256 --apply
```

摘要用于检查一致性，不能证明来源。只使用本人受控的源码和备份。发现未知文件、校验不符、反复提示忙或异常断电，保留现场，核对当前包和独立备份后再处理，不要强制覆盖。
