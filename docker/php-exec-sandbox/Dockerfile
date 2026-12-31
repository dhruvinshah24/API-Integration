# syntax=docker/dockerfile:1
FROM composer:2@sha256:5b2137f112f939a92788ceb5e55f54859d9dbf467a44037cf7760bdda949f365 AS dependencies
WORKDIR /app
COPY laravel/composer.json laravel/composer.lock ./
RUN composer install --no-dev --no-plugins --no-scripts --no-interaction --prefer-dist

FROM php:8.3-cli-alpine@sha256:6af812ec8035623727a7a9bfa41c6e8838e93dcad82e9119f33d9da130c5a472

LABEL org.opencontainers.image.title="iap-php-exec-sandbox" \
      org.opencontainers.image.version="1.1.4"

ENV IAP_PHPUNIT_11_VERSION=11.5.57 IAP_PHPUNIT_12_VERSION=12.5.47

ADD --checksum=sha256:1c11abdb3f030d51decea6c533be6d1f7145c672a06bb1213e466857c2a57b76 https://github.com/phpstan/phpstan/releases/download/2.4.0/phpstan.phar /opt/iap/phpstan.phar
ADD --checksum=sha256:c704fdd37c6c6ab7adb386f31b4e186cd51156801fa9028b5ea8099a2cd7f106 https://phar.phpunit.de/phpunit-${IAP_PHPUNIT_11_VERSION}.phar /opt/iap/phpunit-11.phar
ADD --checksum=sha256:d5bc7a6b007753dc0b96617cd5fd1446502d18a1727f84c7fbb62ac7a1a808ce https://phar.phpunit.de/phpunit-${IAP_PHPUNIT_12_VERSION}.phar /opt/iap/phpunit-12.phar
COPY --chmod=0555 validate.sh /opt/iap/validate.sh
COPY --from=dependencies /app/vendor /opt/iap/laravel/vendor
COPY phpstan.neon phpstan-tests.neon phpstan-tests-autoload.php php.ini phpunit-runner.php laravel-profile.php laravel-test-bootstrap.php /opt/iap/
RUN chmod 0444 /opt/iap/*.phar /opt/iap/*.ini /opt/iap/*.neon /opt/iap/*.php
USER 65532:65532
WORKDIR /tmp
ENTRYPOINT ["/opt/iap/validate.sh"]
