<?php

declare(strict_types=1);

use Composer\InstalledVersions;
use Composer\Semver\Semver;

$file = '/workspace/composer.json';

try {
    $manifest = is_file($file)
        ? json_decode(file_get_contents($file), true, 32, JSON_THROW_ON_ERROR)
        : [];
    $requirements = $manifest['require'] ?? [];
    $devRequirements = $manifest['require-dev'] ?? [];
    if (!is_array($manifest) || !is_array($requirements) || !is_array($devRequirements)) {
        exit(66);
    }

    require '/opt/iap/laravel/vendor/autoload.php';
    $profile = 'generic';
    if (array_key_exists('laravel/framework', $requirements)) {
        $constraint = $requirements['laravel/framework'];
        if (!is_string($constraint)
            || !Semver::satisfies(InstalledVersions::getVersion('laravel/framework'), $constraint)
            || (array_key_exists('php', $requirements)
                && (!is_string($requirements['php'])
                    || !Semver::satisfies(PHP_VERSION, $requirements['php'])))) {
            exit(66);
        }
        $profile = 'laravel';
    }

    if ($argv[1] !== 'tests') {
        echo $profile."\n";
        exit;
    }

    $phpunitConstraints = [];
    foreach ([$requirements, $devRequirements] as $declared) {
        if (array_key_exists('phpunit/phpunit', $declared)) {
            $phpunitConstraints[] = $declared['phpunit/phpunit'];
        }
    }
    $preferredMajors = $profile === 'laravel' ? [12, 11] : [11, 12];
    foreach ($preferredMajors as $major) {
        $version = getenv("IAP_PHPUNIT_{$major}_VERSION");
        if ($version === false) {
            exit(66);
        }
        foreach ($phpunitConstraints as $constraint) {
            if (!is_string($constraint) || !Semver::satisfies($version, $constraint)) {
                continue 2;
            }
        }
        echo $profile.':'.$major."\n";
        exit;
    }
    exit(66);
} catch (Exception) {
    exit(66);
}
