#!/usr/bin/env bash
# 由模板生成本地开发用的环境变量文件：把赋值行里的 __RANDOM_HEX__ 逐个换成新的随机密钥。
# 用法：ops/gen-dev-env.sh <模板路径> <输出路径>
# 目标已存在时拒绝覆盖（退出码 3）——重新生成胡椒会让已发的订阅码全部失效。
# 日志：每行一个 JSON 对象，写到标准错误；密钥本身不会进日志。
set -euo pipefail

readonly PLACEHOLDER="__RANDOM_HEX__"
readonly SECRET_BYTES=32
readonly EXIT_USAGE=2
readonly EXIT_EXISTS=3

log() {
  # log <level> <event> [key=value ...]；这里的取值都是路径或计数，不含需要转义的内容之外的东西。
  local level="$1" event="$2" line pair value
  shift 2
  line="{\"ts\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",\"level\":\"${level}\",\"service\":\"gen-dev-env\",\"event\":\"${event}\""
  for pair in "$@"; do
    value="$(printf '%s' "${pair#*=}" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
    line="${line},\"${pair%%=*}\":\"${value}\""
  done
  printf '%s}\n' "${line}" >&2
}

random_hex() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "${SECRET_BYTES}"
  else
    python3 -c "import secrets, sys; print(secrets.token_hex(int(sys.argv[1])))" "${SECRET_BYTES}"
  fi
}

render() {
  # 逐行处理模板：注释行原样输出，赋值行里的占位符换成各自独立的随机值。
  local template="$1" line secret count=0
  while IFS= read -r line || [ -n "${line}" ]; do
    case "${line}" in
      \#*) ;;
      *"${PLACEHOLDER}"*)
        secret="$(random_hex)"
        line="${line/${PLACEHOLDER}/${secret}}"
        count=$((count + 1))
        ;;
    esac
    printf '%s\n' "${line}"
  done <"${template}"
  log info "render.done" "template=${template}" "secrets_generated=${count}"
}

main() {
  if [ "$#" -ne 2 ]; then
    log error "usage" "expected=<模板路径> <输出路径>" "got_args=$#"
    exit "${EXIT_USAGE}"
  fi
  local template="$1" output="$2"
  if [ ! -f "${template}" ]; then
    log error "template.missing" "template=${template}"
    exit "${EXIT_USAGE}"
  fi
  if [ -e "${output}" ]; then
    log error "output.exists" "output=${output}" "hint=确认要重置时请先手动删除该文件"
    exit "${EXIT_EXISTS}"
  fi
  umask 077
  # 全局变量：EXIT 陷阱在 main 返回之后才执行，局部变量那时已不可见。
  TMP_FILE="$(mktemp "${output}.tmp.XXXXXX")"
  trap 'rm -f "${TMP_FILE}"' EXIT
  render "${template}" >"${TMP_FILE}"
  mv "${TMP_FILE}" "${output}"
  log info "output.written" "output=${output}"
}

main "$@"
