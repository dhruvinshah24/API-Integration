<?php

declare(strict_types=1);

namespace Iap\Sandbox;

const INCOMPLETE = 65;

function run_to_completion(callable $run): never
{
    $status = INCOMPLETE;
    // Only a return from the test application can replace the incomplete status.
    register_shutdown_function(static function () use (&$status): never {
        exit($status);
    });
    $status = $run();
    exit($status);
}

if (realpath($_SERVER['SCRIPT_FILENAME']) === __FILE__) {
    run_to_completion(static function (): int {
        $major = getenv('IAP_PHPUNIT_MAJOR');
        require match ($major) {
            '11' => '/opt/iap/phpunit-11.phar',
            '12' => '/opt/iap/phpunit-12.phar',
        };
        $version = \PHPUnit\Runner\Version::id();
        if ($version !== getenv("IAP_PHPUNIT_{$major}_VERSION")) {
            return INCOMPLETE;
        }
        // Emit the runner identity before project tests or their bootstrap execute.
        echo "IAP_PHPUNIT_VERSION={$version}\n";
        $completion = new class implements \PHPUnit\Event\TestRunner\ExecutionFinishedSubscriber {
            public bool $finished = false;

            public function notify(\PHPUnit\Event\TestRunner\ExecutionFinished $event): void
            {
                $this->finished = true;
            }
        };
        \PHPUnit\Event\Facade::instance()->registerSubscriber($completion);
        $arguments = [
            __FILE__,
            '--no-configuration',
            '--do-not-cache-result',
            '--no-coverage',
            '--fail-on-empty-test-suite',
        ];
        if (getenv('IAP_LARAVEL_TESTS') === '1') {
            $arguments[] = '--bootstrap';
            $arguments[] = '/opt/iap/laravel-test-bootstrap.php';
        }
        $arguments[] = '/workspace/tests';
        $result = (new \PHPUnit\TextUI\Application())->run($arguments);
        return $result === 0 && !$completion->finished ? INCOMPLETE : $result;
    });
}
