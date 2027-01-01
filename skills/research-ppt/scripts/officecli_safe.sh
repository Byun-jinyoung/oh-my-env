#!/bin/sh
# Restrict OfficeCLI to local package inspection and the selected OOXML edit route.
set -eu

if [ "$#" -eq 0 ]; then
    printf '%s\n' 'usage: officecli_safe.sh <local-document command> [arguments]' >&2
    exit 64
fi

case "$1" in
    get|view|query|validate|set|add|remove|move|save|help|--help|--version) ;;
    *) printf '%s\n' "officecli_safe: command blocked: $1" >&2; exit 64 ;;
esac
for argument do
    case "$argument" in
        install|skills|mcp|watch|update|__update-check__|resident|serve|listen)
            printf '%s\n' "officecli_safe: operation blocked: $argument" >&2
            exit 64 ;;
    esac
done

if ! command -v officecli >/dev/null 2>&1; then
    printf '%s\n' 'officecli_safe: officecli is unavailable; installation is a separate action' >&2
    exit 127
fi
export OFFICECLI_NO_AUTO_INSTALL=1
export OFFICECLI_SKIP_UPDATE=1
export OFFICECLI_NO_AUTO_RESIDENT=1
exec officecli "$@"
