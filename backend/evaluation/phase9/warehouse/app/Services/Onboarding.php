<?php
namespace App\Services;
use App\Clients\Depot;
final class Onboarding {
    public function register(Depot $api, string $name) {
        return $api->onboard($name)->throw()->json();
    }
}
