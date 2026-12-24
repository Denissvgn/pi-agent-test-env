kind: upgrade-note
Run `doctor` once after the upgrade and read `docker-seccomp` and `docker-vsock`; update Docker when one of them warns.
A seccomp profile that you gave the Docker daemon (`seccomp-profile` in `daemon.json`), also a stricter one, is no
longer used by the containers of this runner: they use Docker's built-in profile. `docker-seccomp` and a note before a
run say so when the daemon reports a profile of its own. Where the daemon used no profile, a program in a stage that needs
a system call which the built-in profile blocks now fails, as it does on other Docker installations.
