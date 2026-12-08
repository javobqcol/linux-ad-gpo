#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Minimal bilingual (en default, es) string table loader for server installer.

declare -A I18N_MSG=()

i18n_init() {
    local lang_in="${1:-${INSTALL_LANG:-}}"
    if [ -z "$lang_in" ]; then
        case "${LC_ALL:-${LANG:-en}}" in
            es*|ES*) lang_in="es" ;;
            *) lang_in="en" ;;
        esac
    fi
    case "${lang_in,,}" in
        es|es_*) INSTALL_LANG="es" ;;
        *) INSTALL_LANG="en" ;;
    esac
    export INSTALL_LANG

    local base_dir="${LIB_DIR}/i18n"
    # Always load English first as fallback, then overlay Spanish if selected
    # shellcheck source=/dev/null
    source "${base_dir}/en.sh"
    if [ "$INSTALL_LANG" = "es" ] && [ -r "${base_dir}/es.sh" ]; then
        # shellcheck source=/dev/null
        source "${base_dir}/es.sh"
    fi
}

t() {
    local key="$1"
    printf '%s' "${I18N_MSG[$key]:-$key}"
}
