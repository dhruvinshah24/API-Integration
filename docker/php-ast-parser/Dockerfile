# syntax=docker/dockerfile:1

FROM composer:2@sha256:5b2137f112f939a92788ceb5e55f54859d9dbf467a44037cf7760bdda949f365 AS vendor_builder

WORKDIR /app
COPY composer.json composer.lock ./
RUN composer install \
    --no-dev \
    --no-scripts \
    --no-interaction \
    --prefer-dist \
    --no-progress \
    --ignore-platform-req=php

FROM php:8.3-cli-alpine@sha256:6af812ec8035623727a7a9bfa41c6e8838e93dcad82e9119f33d9da130c5a472

LABEL org.opencontainers.image.title="iap-php-ast-parser" \
      org.opencontainers.image.description="Ephemeral read-only PHP AST parser using nikic/php-parser" \
      org.opencontainers.image.version="1.4.1" \
      iap.php_version="8.3.37" \
      iap.nikic_php_parser_version="5.10.0"

WORKDIR /app

COPY --from=vendor_builder /app/vendor /app/vendor
COPY composer.json composer.lock ./
COPY bin/parse_repo.php /app/bin/parse_repo.php
COPY bin/outbound_flow.php /app/bin/outbound_flow.php
COPY bin/laravel_transport.php /app/bin/laravel_transport.php
COPY bin/callable_facts.php /app/bin/callable_facts.php
COPY bin/transactions.php /app/bin/transactions.php

RUN chmod -R a+rX /app \
    && chmod 0555 /app/bin/parse_repo.php

USER 65532:65532

ENTRYPOINT [ \
    "php", \
    "-d", "open_basedir=/repo:/app", \
    "-d", "memory_limit=192M", \
    "-d", "max_execution_time=55", \
    "-d", "display_errors=0", \
    "-d", "log_errors=1", \
    "-d", "disable_functions=exec,passthru,shell_exec,system,proc_open,popen,curl_exec,curl_multi_exec,parse_ini_file,show_source,dl", \
    "/app/bin/parse_repo.php" \
]
