# Builds the Linux installers into release/:
#   docker build -f scripts/linux.Dockerfile --output release .
# What is compiled here (the engine, the terminal) needs at least the C library of the system it was built on, so this is
# an old one: that of Debian 11 and Ubuntu 20.04. Python comes from uv, with current libraries of its own (OpenSSL,
# SQLite) instead of the old ones of Debian.
FROM node:24-bullseye AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/
RUN UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_BIN_DIR=/usr/local/bin uv python install 3.13
WORKDIR /app
COPY . .
RUN npm run setup && npm run pack

FROM scratch
COPY --from=build /app/release /
