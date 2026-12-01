# syntax=docker/dockerfile:1
# The build manager resolves the configured base for each build.
ARG BASE_IMAGE=scratch
FROM ${BASE_IMAGE} AS packages
ARG APT_MIRROR=

USER root
RUN --mount=type=bind,source=install-core.sh,target=/tmp/install-core.sh \
    --mount=type=cache,target=/var/cache/kali-build/archives \
    --mount=type=bind,source=packages.lock.tsv,target=/tmp/packages.lock.tsv \
    --mount=type=bind,source=runtime-packages,target=/tmp/runtime-packages \
    APT_ARCHIVES_DIR=/var/cache/kali-build/archives APT_MIRROR="$APT_MIRROR" \
    /bin/sh /tmp/install-core.sh /tmp/packages.lock.tsv /tmp/runtime-packages

FROM packages AS recipe-build
RUN --network=none --mount=type=bind,source=install-conda.sh,target=/tmp/install-conda.sh \
    --mount=type=bind,source=conda,target=/tmp/locked-conda \
    /bin/sh /tmp/install-conda.sh /tmp/locked-conda
# Recipes may fetch language dependencies while installing. The verification
# stage below stays offline, so a passing build still proves the image runs
# without network access.
RUN --mount=type=bind,source=install-recipes.sh,target=/tmp/install-recipes.sh \
    --mount=type=bind,source=sources,target=/tmp/locked-sources \
    --mount=type=cache,target=/opt/conda/pkgs \
    /bin/sh /tmp/install-recipes.sh /tmp/locked-sources /opt/kali-pentest/tools \
    /opt/kali-pentest/links /opt/kali-pentest/environments

FROM packages AS runtime
COPY --from=recipe-build /opt/conda/ /opt/conda/
COPY --from=recipe-build /opt/kali-pentest/tools/ /opt/kali-pentest/tools/
COPY --from=recipe-build /opt/kali-pentest/links/ /usr/local/bin/
COPY --from=recipe-build /opt/kali-pentest/environments/ /opt/kali-pentest/environments/

RUN groupadd --gid 10001 kali \
    && useradd --uid 10001 --gid kali --no-create-home \
        --home-dir /opt/kali-pentest/home/tool --shell /bin/bash kali \
    && install -d -m 0755 /opt/kali-pentest/inventory /opt/kali-pentest/home \
    && install -d -m 0755 -o kali -g kali /workspace /opt/kali-pentest/home/tool \
    && install -m 0644 -o kali -g kali /etc/skel/.bashrc /etc/skel/.profile /opt/kali-pentest/home/tool/ \
    && if [ -x /opt/conda/bin/conda ]; then ln -s /opt/conda/bin/conda /usr/local/bin/conda; fi

RUN --network=none --mount=type=bind,source=runtime-packages,target=/tmp/runtime-packages \
    --mount=type=bind,source=sudoers-kali,target=/tmp/sudoers-kali \
    if grep -qx sudo /tmp/runtime-packages; then \
        install -o root -g root -m 0440 /tmp/sudoers-kali /etc/sudoers.d/core-kali \
            && visudo -c; \
    fi

# Use the Kali Nmap binary without its privileged wrapper or file capabilities.
RUN --network=none set -eu; \
    if [ -x /usr/lib/nmap/nmap ]; then \
        capabilities=$(getcap /usr/lib/nmap/nmap); \
        if [ -n "$capabilities" ]; then setcap -r /usr/lib/nmap/nmap; fi; \
        ln -s /usr/lib/nmap/nmap /usr/local/bin/nmap; \
    fi

# Keep one dictionary path that CLI fuzzers can reference regardless of packaging.
RUN --network=none set -eu; \
    if [ -d /usr/share/seclists ] && [ ! -e /usr/share/wordlists/seclists ]; then \
        mkdir -p /usr/share/wordlists; \
        ln -s /usr/share/seclists /usr/share/wordlists/seclists; \
    fi

ENV HOME=/opt/kali-pentest/home/tool
USER kali:kali
WORKDIR /workspace
RUN --network=none --mount=type=bind,source=verify-core.sh,target=/tmp/verify-core.sh \
    /bin/sh /tmp/verify-core.sh

USER root
COPY --chmod=0444 tools.json /opt/kali-pentest/inventory/tools.json
COPY --chmod=0555 ktools /usr/local/bin/ktools
COPY --chmod=0444 ktools-welcome.sh /etc/profile.d/ktools-welcome.sh
RUN printf '\n. /etc/profile.d/ktools-welcome.sh\n' >> /etc/bash.bashrc
ENV ENV=/etc/profile.d/ktools-welcome.sh

USER kali:kali
ENTRYPOINT []
CMD ["/bin/bash"]
