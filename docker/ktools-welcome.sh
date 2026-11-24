case "$-" in
    *i*) ;;
    *) return 0 ;;
esac
[ -t 1 ] || return 0

(
    umask 077
    if mkdir "/tmp/ktools-welcome-$(id -u)" 2>/dev/null; then
        printf '\n%s\n\n' 'Kali Core · ktools'
        printf '  %-20s %s\n' \
            'ktools list' 'List the installed tools' \
            'ktools info nmap' 'Show details for a tool' \
            'ktools verify' 'Check installed tools' \
            'ktools --help' 'Show all commands'
        printf '\n'
    fi
)
