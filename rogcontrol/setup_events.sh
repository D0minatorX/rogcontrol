# Sourced by install.sh; ordinary terminal output stays unchanged.
setup_event() {
    [ "${ROGCONTROL_SETUP_CHILD:-0}" = 1 ] || return 0
    local field
    printf '@ROGSETUP'
    for field in "$@"; do
        field="${field//$'\t'/ }"
        field="${field//$'\n'/ }"
        field="${field//$'\r'/ }"
        printf '\t%s' "$field"
    done
    printf '\n'
}
