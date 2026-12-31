#!/bin/sh
# Local simulation only. Never forward arbitrary arguments to full.py.
set -eu
cd -P "$(dirname "$0")"
printf '%s\n' '极客厅 ZLiving 0.3-dev | Mac 离线演练' \
    '仅操作本地模拟目录，不连接极空间，不启动桌面或服务。'
gui=no
if [ -t 0 ] && [ -z "${SSH_CONNECTION:-}" ] && [ -x /usr/bin/osascript ] && [ "${1:-}" != --text ]
then
    gui=yes
fi
menu="A  新手一键演练：安装、升级、回退与卸载（自动清理）
1  安装 / 切换为基础桌面
2  安装 / 切换为全组件（含模拟自启）
3  检查当前文件与备份
4  撤销中断的操作
5  回到上次变更前（首次安装前为空）
6  卸载模拟组件，保留快照
7  查看升级差异（只读）
8  升级当前版本（保留组件和自启）
9  版本切换、服务接管与恢复自测（临时目录）
U  单次联网检查稳定版（对比源码版本，不下载程序）"
message='仅在 Mac 模拟目录操作，不连接极空间。基础版会移除模拟的可选组件。'
while true
do
    if [ "$gui" = yes ]
    then
        if ! choice=$(/usr/bin/osascript -e '
            on run argv
                set choices to paragraphs of (item 1 of argv)
                set picked to choose from list choices with title "极客厅 · Mac 离线演练" with prompt (item 2 of argv) OK button name "执行演练" cancel button name "退出"
                if picked is false then return "0"
                return character 1 of (item 1 of picked)
            end run' "$menu" "$message")
        then
            gui=no
            continue
        fi
    else
        printf '%s\n' '' "$menu" '0  退出'
        printf '选择操作：'
        IFS= read -r choice || exit 0
    fi
    case "$choice" in
        U|u)
            if ! message=$(python3 -IB updates.py); then
                message="更新检查不可用，保留原版本。"
            fi
            printf '%s\n' "$message"
            continue ;;
        A|a)
            if output=$(python3 -IB full.py --browser --player --rehearse 2>&1); then
                message="演练完成：安装、升级、中断恢复、回退和卸载均通过。模拟资料已清理，未连接极空间。"
            else
                message="演练未通过。请核对 Python 版本及源码完整性，勿使用管理员权限。"
            fi
            printf '%s\n' "$output" "$message"
            continue ;;
        1) set -- install ;;
        2) set -- install --browser --player --autostart ;;
        3) set -- status ;;
        4) set -- recover ;;
        5) set -- restore ;;
        6) set -- uninstall ;;
        7) set -- upgrade-plan ;;
        8) set -- upgrade ;;
        0) exit 0 ;;
        9) if message=$(
                python3 -IB recovery.py self-test 2>&1 || exit 1
                python3 -IB slot_check.py 2>&1 || exit 1
                python3 -IB service_trial.py 2>&1
            ); then
               printf '%s\n' "$message"
           else
               printf '%s\n' "$message" >&2
               message="恢复自测未通过，请查看终端提示。"
           fi
           continue ;;
        *) printf '%s\n' '请输入 0 到 9、A 或 U。'
           continue ;;
    esac
    if output=$(python3 -IB full.py --lab "$@" 2>&1)
    then
        message=$(printf '%s\n' "$output" | sed '1d;/^最近提交：/d')
    else
        message="演练暂停，请查看终端提示。不要使用 sudo 或手动覆盖文件。"
        printf '%s\n' "$message"
    fi
    printf '%s\n' "$output"
done
