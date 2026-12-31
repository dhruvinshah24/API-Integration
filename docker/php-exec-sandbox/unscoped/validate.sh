#!/bin/sh
set -eu
mode="$1"
shift
profile=generic
if [ "$mode" = static ] || [ "$mode" = tests ]; then
    profile=$(php -c /opt/iap/php.ini /opt/iap/laravel-profile.php "$mode") || exit "$?"
fi
case "$mode" in
    lint)
        result=0
        for file do
            php -c /opt/iap/php.ini -l "$file" || result=1
        done
        exit "$result"
        ;;
    static)
        if [ "$profile" = laravel ]; then
            set -- --autoload-file=/opt/iap/laravel/vendor/autoload.php "$@"
        fi
        exec php -c /opt/iap/php.ini /opt/iap/phpstan.phar analyse \
            --configuration=/opt/iap/phpstan.neon --no-interaction --no-progress --debug "$@"
        ;;
    tests)
        if [ "${profile%:*}" = laravel ]; then
            export IAP_LARAVEL_TESTS=1
        fi
        export IAP_PHPUNIT_MAJOR="${profile#*:}"
        exec php -c /opt/iap/php.ini /opt/iap/phpunit-runner.php
        ;;
    *) exit 64 ;;
esac
