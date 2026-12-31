<?php

declare(strict_types=1);

$loader = require '/opt/iap/laravel/vendor/autoload.php';

// Laravel's fake middleware still needs a Guzzle transport. Unmatched HTTP
// requests must fail without invoking a real transport, even on loopback.
\GuzzleHttp\Utils::setDefaultHandlerFactory(static fn () => static fn (
    \Psr\Http\Message\RequestInterface $request
) => new \GuzzleHttp\Promise\RejectedPromise(
    new \GuzzleHttp\Exception\ConnectException('Network is disabled in the sandbox.', $request)
));

foreach (['App' => 'app', 'Tests' => 'tests', 'Database\\Factories' => 'database/factories',
    'Database\\Seeders' => 'database/seeders'] as $namespace => $path) {
    $loader->addPsr4($namespace.'\\', '/workspace/'.$path);
}

// Cache files may be generated only in the container's private, ephemeral tmpfs.
$settings = [
    'APP_BASE_PATH' => '/workspace',
    'APP_ENV' => 'testing',
    'APP_KEY' => 'base64:'.base64_encode(random_bytes(32)),
    'APP_CONFIG_CACHE' => '/tmp/laravel-config.php',
    'APP_PACKAGES_CACHE' => '/tmp/laravel-packages.php',
    'APP_SERVICES_CACHE' => '/tmp/laravel-services.php',
    'APP_EVENTS_CACHE' => '/tmp/laravel-events.php',
    'APP_ROUTES_CACHE' => '/tmp/laravel-routes.php',
    'CACHE_STORE' => 'array',
    'DB_CONNECTION' => 'sqlite',
    'DB_DATABASE' => ':memory:',
    'SESSION_DRIVER' => 'array',
    'MAIL_MAILER' => 'array',
    'QUEUE_CONNECTION' => 'sync',
    'VIEW_COMPILED_PATH' => '/tmp',
    'LOG_CHANNEL' => 'stderr',
];
$_ENV = $settings + $_ENV;
$_SERVER = $settings + $_SERVER;
