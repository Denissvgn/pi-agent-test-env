# A project's toolchain on an admitted image; see references/PROJECTS.md, "A project image on an admitted image".
FROM pi-base
USER root
RUN apt-get update && apt-get install -y --no-install-recommends shellcheck && rm -rf /var/lib/apt/lists/*
USER node
