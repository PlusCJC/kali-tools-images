case "$-" in
    *i*) ;;
    *) return 0 ;;
esac
[ -t 1 ] || return 0

(
    umask 077
    if mkdir /tmp/ktools-welcome 2>/dev/null; then
        dictionaries='Not installed'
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
            'ktools dictionaries' 'Show dictionary status and download options' \
            'ktools --help' 'Show all commands'
        printf '  %-20s %s\n' \
            'wordlists' "$dictionaries"
        if [ "$dictionaries" = 'Not installed' ]; then
            printf '\n%s\n' 'Dictionaries are not bundled; download one yourself when a scan needs it:'
            printf '%s\n' \
                '  sudo apt-get update && sudo apt-get install -y seclists' \
                '  git clone --depth 1 https://github.com/danielmiessler/SecLists /workspace/seclists' \
                'Then pass the path explicitly, for example:' \
                '  ffuf -w /usr/share/seclists/Discovery/Web-Content/raft-medium-directories.txt:FUZZ -u http://target/FUZZ'
        fi
        printf '\n'
    fi
)
