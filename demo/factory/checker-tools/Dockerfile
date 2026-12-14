# Trusted toolchain provisioning only; no product source or credentials in this build context.
FROM maven@sha256:93b8a14ea2f412782e4e842651273b4d903e35cc496284f178fbbe2d67d00976 AS jdk
# mcr.microsoft.com/playwright:v1.66.0-noble (the npm playwright pin must match this tag)
FROM mcr.microsoft.com/playwright@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe
COPY --from=jdk /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH=/opt/java/openjdk/bin:$PATH
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
WORKDIR /opt/aeion-checker
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund --cache /opt/npm-cache \
    && chmod -R a+rX /opt/aeion-checker /opt/npm-cache
USER pwuser
WORKDIR /workspace
