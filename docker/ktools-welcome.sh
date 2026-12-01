case "$-" in
    *i*) ;;
    *) return 0 ;;
esac
[ -t 1 ] || return 0

(
    umask 077
    if mkdir /tmp/ktools-welcome 2>/dev/null; then
        dictionaries='Not installed; rebuild with WORDLISTS=basic or full'
        if [ -d /usr/share/seclists ]; then
            dictionaries='Installed at /usr/share/seclists'
        elif [ -n "$(ls -A /usr/share/wordlists 2>/dev/null)" ]; then
            dictionaries='Installed at /usr/share/wordlists'
        fi
        printf '\n%s\n\n' 'Kali Core · ktools'
        printf '  %-20s %s\n' \
            'ktools list' 'List the installed tools' \
            'ktools info nmap' 'Show details for a tool' \
            'ktools verify' 'Check installed tools' \
            'ktools --help' 'Show all commands'
        printf '  %-20s %s\n' \
            'wordlists' "$dictionaries"
        printf '\n'
    fi
)
