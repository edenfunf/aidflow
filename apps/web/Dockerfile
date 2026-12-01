# Node.js 24 is the active LTS line (supported until 2028-04). The tag is
# pinned to an exact release so a rebuild cannot silently change the runtime;
# raise both FROM lines together when a 24.x security release is published.
FROM node:26.13.1-alpine3.24 AS deps
WORKDIR /app
# The lockfile is mandatory: without it the build fails instead of resolving
# floating versions. --ignore-scripts: nothing the Next.js build needs has an
# install script, so none is run.
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

# Builds on top of the installed dependencies (no second copy of node_modules;
# .dockerignore keeps a local node_modules out of the context).
FROM deps AS builder
COPY . .
# NEXT_PUBLIC_* is inlined into the client bundle at build time. Default is
# EMPTY so the runtime api.<host> fallback in lib/api.ts survives compilation;
# pass the build arg only when you want a fixed API origin baked in.
ARG NEXT_PUBLIC_API_BASE_URL=""
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
# sites allowed to iframe /embed/{slug} (frame-ancestors); read by next.config.js at build
ARG EMBED_ALLOWED_ORIGINS=""
ENV EMBED_ALLOWED_ORIGINS=$EMBED_ALLOWED_ORIGINS
ENV NEXT_TELEMETRY_DISABLED=1
ENV NEXT_OUTPUT=standalone
RUN npm run build

FROM node:26.13.1-alpine3.24 AS runner
WORKDIR /app
# Apply the Alpine security updates published since the base image was built,
# and remove the package managers: the server only ever runs `node server.js`,
# so npm / npx / corepack / yarn would be unused code.
RUN apk upgrade --no-cache \
 && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
           /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
           /usr/local/bin/yarn /usr/local/bin/yarnpkg /opt/yarn-*
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
# The standalone server binds to $HOSTNAME, which the container runtime sets
# to the container's own name: listen on every interface instead, so the
# published port and the health check on 127.0.0.1 both reach it.
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
COPY --from=builder --chown=node:node /app/public ./public
COPY --from=builder --chown=node:node /app/.next/standalone ./
COPY --from=builder --chown=node:node /app/.next/static ./.next/static
COPY --from=builder --chown=node:node /app/security-headers.cjs ./security-headers.cjs
# Run as the image's built-in unprivileged user.
USER node
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD wget -q -O /dev/null "http://127.0.0.1:${PORT:-3000}/robots.txt" || exit 1
# security-headers.cjs adds the baseline security headers to the responses
# next.config.js cannot reach (Next's own redirects and error answers).
CMD ["node", "--require", "./security-headers.cjs", "server.js"]
