# The Project 4 recording environment as a container: Ubuntu 22.04 with the same gdb (12.1),
# binutils, gcc and llvm the grading image installs, plus this tool on PATH.
#
#   docker build -t lo-debugger-oracle .
#   docker run --rm -v "$PWD":/work lo-debugger-oracle \
#       lo-debugger-oracle --batch mytest.script mytest.g.bin > mytest.transcript
#   docker run --rm -it -v "$PWD":/work lo-debugger-oracle          # a shell with as, cc, gdb
#
# podman accepts the same commands. If gdb reports "ptrace: Operation not permitted", add
# --cap-add=SYS_PTRACE to docker run.
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        gdb \
        binutils \
        gcc \
        libc6-dev \
        llvm \
        make \
        ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && gdb --version | head -1 \
 && gdb -batch -nx -ex 'python import gdb; print("gdb python ok")'

COPY bin/ /opt/lo-debugger-oracle/bin/
COPY oracle/ /opt/lo-debugger-oracle/oracle/
RUN chmod +x /opt/lo-debugger-oracle/bin/lo-debugger-oracle \
 && ln -s /opt/lo-debugger-oracle/bin/lo-debugger-oracle /usr/local/bin/lo-debugger-oracle

# Mount the directory holding your triple and -g binary here.
WORKDIR /work
CMD ["bash"]
