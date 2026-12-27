# The image that visitors talk to: Nginx together with the finished website.
#
# The first stage builds the website with Node.js. The result is a folder with HTML, CSS and
# JavaScript files, so the finished image contains neither Node.js nor our source code.

# $BUILDPLATFORM: these files are the same for every kind of computer, so build them natively.
FROM --platform=$BUILDPLATFORM node:24.24.0-slim AS builder
WORKDIR /srv/website
COPY package.json package-lock.json ./
# "npm ci" installs exactly the versions of the lock file. No package may run programs of its
# own while it is installed: a stolen package would do its harm there.
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY . .
# Everything that starts with VITE_ becomes part of the public JavaScript files. NEVER pass a
# password here.
ARG VITE_MAP_TILE_URL=""
ARG VITE_MAP_ATTRIBUTION=""
RUN npm run build

FROM nginx:1.30.9-alpine
# The image has start scripts for other uses. Here, they would only fill the log.
ENV NGINX_ENTRYPOINT_QUIET_LOGS=1
COPY nginx.conf /etc/nginx/nginx.conf
COPY --from=builder /srv/website/dist /usr/share/nginx/html
