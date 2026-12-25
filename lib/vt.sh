#!/usr/bin/env bash
# vps-toolkit 快捷命令。安装时由 vps.sh 加载，安装后可独立运行。

vt_cache_path() {
    if [[ $1 == /usr/local/bin/vt ]]; then
        printf '%s\n' /usr/local/share/vps-toolkit/vt.tar.gz
    else
        printf '%s\n' "$1.cache.tar.gz"
    fi
}

vt_ready() {
    local file
    for file in vps.sh lib/common.sh lib/vt.sh scripts/deploy.sh templates/xray-routing.jq; do
        [[ -s "$1/$file" ]] || return 1
    done
    bash -n "$1/vps.sh" && bash -n "$1/lib/common.sh" && bash -n "$1/lib/vt.sh"
}

# 同目录写完再替换，避免中断或并发启动破坏已有副本。
vt_cache() (
    local tmp
    tmp=$(mktemp "$2.XXXXXXXX") || return 1
    trap 'rm -f -- "$tmp"' EXIT
    tar -czf "$tmp" -C "$1" vps.sh lib scripts templates &&
        mv -f -- "$tmp" "$2"
)

# 仅在安装时加载上面的函数。
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then return 0; fi
set -euo pipefail

archive=https://codeload.github.com/changshengyu/vps-toolkit/tar.gz/refs/heads/main
cache=$(vt_cache_path "$0")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

# 下载失败时用独立目录解压缓存，不混用两个版本的文件。
if curl -q -fsS --proto '=https' --connect-timeout 3 --max-time 8 -o "$work/main.tar.gz" "$archive" &&
   mkdir "$work/main" &&
   tar -xzf "$work/main.tar.gz" -C "$work/main" --strip-components=1 &&
   vt_ready "$work/main"; then
    root=$work/main
    if [[ -w "${cache%/*}" ]] && ! vt_cache "$root" "$cache"; then
        echo 'vt: 本地副本更新失败，继续运行在线版本。' >&2
    fi
elif [[ -r "$cache" ]] && mkdir "$work/local" &&
     tar -xzf "$cache" -C "$work/local" && vt_ready "$work/local"; then
    root=$work/local
    echo 'vt: 在线版本暂不可用，正在使用本地副本。' >&2
else
    echo 'vt: 在线版本和本地副本均不可用，请从完整仓库运行 bash vps.sh shortcut 重新安装。' >&2
    exit 1
fi

# 只分派一次。业务命令失败时保留退出码，不能用本地版本重做。
bash "$root/vps.sh" "$@"
