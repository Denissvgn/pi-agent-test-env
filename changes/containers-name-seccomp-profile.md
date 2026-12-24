kind: security
Containers are now started with Docker's built-in seccomp profile by name. Earlier versions, including 4.11.0, used the
daemon's default, which is no filter on some installations, among them several versions of Docker Desktop before
[4.42.0](https://docs.docker.com/desktop/release-notes/#4420); there a container had fewer kernel restrictions than
intended, and no network mode controlled AF_VSOCK sockets. `doctor` has the new check `docker-seccomp`, which warns when
the daemon reports another profile than the built-in one, no seccomp support or nothing that can be read; a run prints a
note for the first two. `--network endpoint-only` is refused with `egress-not-contained` when the daemon reports no
seccomp support.

On AMD64, Docker's built-in seccomp profile does not stop a 32-bit program from opening AF_VSOCK sockets, which no
network mode of this tool controls; use Docker Engine [29.8.0](https://docs.docker.com/engine/release-notes/29/#2980) or
later with AppArmor or SELinux, or on Windows Docker Desktop
[4.98.0](https://docs.docker.com/desktop/release-notes/#4980) with WSL 3.0.3 or later
([CVE-2026-112917](https://www.cve.org/CVERecord?id=CVE-2026-112917)). This holds for this version and all earlier ones.
The new check `docker-vsock` of `doctor` warns about an AMD64 engine that is older or reports neither AppArmor nor
SELinux, and a run with `endpoint-only` prints a note. Neither sees the WSL version or an SELinux policy that is too old.
