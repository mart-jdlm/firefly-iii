# Stage 1: the page's ES modules and stylesheet become one minified file each (no cascade of 30
# requests on a slow link). The sources in static/ are untouched and still work without this stage.
FROM node:22-alpine AS bundle
WORKDIR /b
RUN npm i esbuild@0.25 --silent --no-audit --no-fund
COPY static /b/static
RUN node_modules/.bin/esbuild static/js/main.js --bundle --minify --format=esm --target=es2022 --outfile=dist/app.js \
 && node_modules/.bin/esbuild static/app.css --minify --outfile=dist/app.css

FROM python:3.13-alpine

RUN apk add --no-cache tzdata

COPY *.py index.html /app/
COPY static /app/static
COPY --from=bundle /b/dist /app/dist
USER nobody
CMD ["python", "/app/app.py"]
