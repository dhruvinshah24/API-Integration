<?php

declare(strict_types=1);

if (getenv('IAP_LARAVEL_TESTS') === '1') {
    require_once '/opt/iap/laravel/vendor/autoload.php';
}
require_once match (getenv('IAP_PHPUNIT_MAJOR')) {
    '11' => '/opt/iap/phpunit-11.phar',
    '12' => '/opt/iap/phpunit-12.phar',
};
