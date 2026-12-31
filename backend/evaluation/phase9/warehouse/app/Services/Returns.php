<?php
namespace App\Services;
final class Returns {
    public function send(array $lines) {
        return app(config('returns.driver'))->dispatch($lines);
    }
}
