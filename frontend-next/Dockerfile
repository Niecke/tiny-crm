FROM node:24.24.0-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS builder
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Git commit of this build, passed in from CI. Baked into the bundle (shown on
# the System page) and written to version.json, which the smoke test compares
# against the backend's and open tabs poll to reload after a deploy. The build
# time is baked in beside it, in the backend's format, and so is the product
# version CI works out ("v0.1.0" for a release, "v0.1.0-abc1234" otherwise).
ARG GIT_COMMIT=dev
ENV VITE_GIT_COMMIT=$GIT_COMMIT
ARG APP_VERSION=dev
ENV VITE_APP_VERSION=$APP_VERSION
RUN echo "{\"version\":\"$GIT_COMMIT\"}" > public/version.json && \
    VITE_BUILD_TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%SZ") npm run build

# Static files only: Node exists in the build stage and nowhere after it.
FROM caddy:alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0

# Alpine security updates land in the stable branch before caddy:alpine is
# rebuilt on top of them, so take them here rather than wait — the same as the
# backend image does.
RUN apk upgrade --no-cache

RUN addgroup -g 10001 -S caddy && adduser -u 10001 -D -S -G caddy caddy

# The base image grants /usr/bin/caddy cap_net_bind_service. We listen on 8080 and
# don't need it, and with allowPrivilegeEscalation: false plus drop: ["ALL"] the
# kernel refuses to exec a binary carrying a file capability (EPERM).
RUN setcap -r /usr/bin/caddy

ENV XDG_CONFIG_HOME=/tmp/config \
    XDG_DATA_HOME=/tmp/data

COPY --from=builder /app/dist /srv
COPY Caddyfile /etc/caddy/Caddyfile

USER 10001

EXPOSE 8080
