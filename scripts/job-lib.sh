# shellcheck shell=bash
# verify.sh 与 e2e.sh 共用：并行跑、收齐退出码、中断时一个不留。由它们引用，不单独执行。兼容 bash 3.2。

readonly STOP_GRACE_S="${JOB_STOP_GRACE_S:-10}"

wait_all() {
  # wait_all <进程号…>：全部等完；有一个不是 0 就返回 1。结果只认退出码，不靠日志目录里的文件传：
  # 那个目录随时可能被删，磁盘写满时也写不进去，而那时恰恰是有失败要报。
  local rc=0 pid
  for pid in "$@"; do wait "${pid}" || rc=1; done
  return "${rc}"
}

stop_group() {
  # stop_group <进程组>：给一点时间自己收尾，到时强杀。
  local group="$1" waited=0
  kill -s TERM -- "-${group}" 2>/dev/null || return 0
  while kill -0 -- "-${group}" 2>/dev/null; do
    if [ "${waited}" -ge $((STOP_GRACE_S * 10)) ]; then
      kill -s KILL -- "-${group}" 2>/dev/null
      return 0
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
}

run_interruptible() {
  # run_interruptible <命令…>：返回命令的退出码。
  # 命令连同它起的所有后台进程在同一个进程组里。直接在本进程里起的话，后台进程会忽略 Ctrl-C，
  # 只有本脚本退出，十来个测试进程（或占着端口的中继）继续跑。
  local child rc=0
  set -m # 只为了让下一行自成一个进程组
  "$@" </dev/null &
  child=$!
  set +m
  trap 'stop_group "${child}"; printf "已中断\n" >&2; exit 130' INT
  trap 'stop_group "${child}"; printf "已中断\n" >&2; exit 143' TERM
  trap 'stop_group "${child}"; exit 129' HUP
  wait "${child}" || rc=$?
  trap - INT TERM HUP
  return "${rc}"
}
