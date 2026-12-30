FROM apache/dolphinscheduler-standalone-server:3.4.0
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pymysql python3-cryptography curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/platform/bin /opt/platform/jobs /opt/datax
ADD generated/runtime.tar.gz /opt/
COPY init.py generated/*.py generated/start_worker.sh /opt/platform/bin/
# Keep upstream task logging and sensitive-data masking. History is measured in hours.
RUN sed -i 's|<maxFileSize>200MB</maxFileSize>|<maxFileSize>20MB</maxFileSize>|; s|<totalSizeCap>50GB</totalSizeCap>|<totalSizeCap>200MB</totalSizeCap>|' \
    /opt/dolphinscheduler/standalone-server/conf/logback-spring.xml
ENV DATAX_JAVA_HOME=/opt/java/openjdk
CMD ["bash", "/opt/platform/bin/start_worker.sh"]
