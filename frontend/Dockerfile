# Trustee Matcher frontend — Next.js 15 on Node 20.
#
# Three-stage build (standard Next.js Docker pattern):
#   1. deps     — install node_modules with cache-friendly layering
#   2. builder  — compile the Next.js app, emit .next/standalone
#   3. runner   — copy just the standalone bundle into a tiny image
#
# The standalone output (configured in next.config.js) ships only
# the production node_modules the app actually uses, so the runtime
# image is ~150MB instead of ~700MB.

# --- Stage 1: dependencies ----------------------------------------
FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

# --- Stage 2: build -----------------------------------------------
FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
# BACKEND_URL is read by next.config.js at request time (server-side
# rewrites), so we don't bake it into the build. Fly secrets supply
# it at runtime.
RUN npm run build

# --- Stage 3: runtime ---------------------------------------------
FROM node:20-alpine AS runner
WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

# Run as a non-root user — defence-in-depth against a hypothetical
# Next.js RCE; even if exploited the attacker can't fiddle with
# system files.
RUN addgroup -S nodejs && adduser -S nextjs -G nodejs

# Public assets live outside the standalone bundle, copy them in.
COPY --from=builder /app/public ./public

# The standalone bundle includes its own server.js + the minimum
# node_modules. The static folder isn't included by Next.js (intentional
# — usually behind a CDN), so we copy it across explicitly.
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs
EXPOSE 3000

CMD ["node", "server.js"]
