ARG BUILD_FROM
FROM ${BUILD_FROM}

# libatomic1 is required by Playwright's bundled Node before --with-deps can run.
# Use Debian base for Playwright stability (glibc-based runtime).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    libatomic1 \
    python3 \
    python3-pip \
    && rm -rf /var/lib/apt/lists/*

# Install Python packages
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --break-system-packages --no-cache-dir -r /tmp/requirements.txt

# Install Chromium and required system dependencies for Playwright.
RUN python3 -m playwright install chromium --with-deps \
    && rm -rf /var/lib/apt/lists/*

# Copy add-on scripts
COPY *.py /app/
COPY run.sh /run.sh
RUN chmod +x /run.sh

WORKDIR /app

# Fail the build if the driver or headless Chromium cannot start (no portal access).
RUN python3 /app/smoke_browser.py
CMD ["/run.sh"]
