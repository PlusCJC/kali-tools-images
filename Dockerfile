# syntax=docker/dockerfile:1
# The build manager supplies the digest-pinned base image from the approved lock.
ARG BASE_IMAGE=scratch
FROM ${BASE_IMAGE} AS packages

USER root
RUN --mount=type=bind,source=install-core.sh,target=/tmp/install-core.sh \
    --mount=type=bind,source=packages.lock.tsv,target=/tmp/packages.lock.tsv \
    /bin/sh /tmp/install-core.sh /tmp/packages.lock.tsv

FROM packages AS recipe-build
RUN --network=none --mount=type=bind,source=install-conda.sh,target=/tmp/install-conda.sh \
    --mount=type=bind,source=conda,target=/tmp/locked-conda \
    /bin/sh /tmp/install-conda.sh /tmp/locked-conda /opt/kali-pentest/environments
RUN --network=none --mount=type=bind,source=install-recipes.sh,target=/tmp/install-recipes.sh \
    --mount=type=bind,source=sources,target=/tmp/locked-sources \
    /bin/sh /tmp/install-recipes.sh /tmp/locked-sources /opt/kali-pentest/tools \
    /opt/kali-pentest/links /opt/kali-pentest/environments

FROM packages AS runtime
COPY --from=recipe-build /opt/conda/ /opt/conda/
COPY --from=recipe-build /opt/kali-pentest/tools/ /opt/kali-pentest/tools/
COPY --from=recipe-build /opt/kali-pentest/links/ /usr/local/bin/
COPY --from=recipe-build /opt/kali-pentest/environments/ /opt/kali-pentest/environments/

RUN install -d -m 0755 /opt/kali-pentest/inventory /opt/kali-pentest/home \
    && install -d -m 0755 -o 10001 -g 10001 /workspace /opt/kali-pentest/home/tool

ENV HOME=/opt/kali-pentest/home/tool
USER 10001:10001
WORKDIR /workspace
RUN --network=none --mount=type=bind,source=verify-core.sh,target=/tmp/verify-core.sh \
    /bin/sh /tmp/verify-core.sh

USER root
COPY --chmod=0444 tools.json /opt/kali-pentest/inventory/tools.json
COPY --chmod=0555 ktools /usr/local/bin/ktools
RUN --network=none set -e; \
    dpkg-query -W -f='${Package}\t${Architecture}\t${Version}\t${db:Status-Status}\n' > /tmp/packages.raw; \
    awk -F '\t' '$4 == "installed" {print $1 "\t" $2 "\t" $3}' /tmp/packages.raw > /tmp/packages.tsv; \
    LC_ALL=C sort /tmp/packages.tsv > /opt/kali-pentest/inventory/packages.tsv; \
    chmod 0444 /opt/kali-pentest/inventory/packages.tsv; \
    rm /tmp/packages.raw /tmp/packages.tsv

USER 10001:10001
ENTRYPOINT []
CMD ["/bin/sh"]
