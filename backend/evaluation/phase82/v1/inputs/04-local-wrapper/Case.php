<?php
namespace OperationEvidence\Case04;

use Illuminate\Support\Facades\Http;
final class Wrapper {
    public function post($url) { return ['url' => $url]; }
}
final class Entry {
    public function __construct(private Wrapper $client) {}
    public function run() {
        return $this->client->post('https://orders.example.test/v2/orders'); // @s1
    }
}
