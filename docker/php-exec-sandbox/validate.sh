#!/bin/sh
set -eu
mode="$1"
shift
profile=generic
if [ "$mode" = static ] || [ "$mode" = tests ]; then
    profile=$(php -c /opt/iap/php.ini /opt/iap/laravel-profile.php "$mode") || exit "$?"
elif [ "$mode" = scoped-static ]; then
    profile=$(php -c /opt/iap/php.ini /opt/iap/laravel-profile.php tests) || exit "$?"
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
    scoped-static|tests)
        if [ "${profile%:*}" = laravel ]; then
            export IAP_LARAVEL_TESTS=1
        fi
        export IAP_PHPUNIT_MAJOR="${profile#*:}"
        if [ "$mode" = scoped-static ]; then
            exec php -c /opt/iap/php.ini -d memory_limit=224M /opt/iap/phpstan.phar analyse \
                --configuration=/opt/iap/phpstan-tests.neon \
                --autoload-file=/opt/iap/phpstan-tests-autoload.php \
                --no-interaction --no-progress --debug -vvv "$@"
        fi
        exec php -c /opt/iap/php.ini /opt/iap/phpunit-runner.php "$@"
        ;;
    *) exit 64 ;;
esac
