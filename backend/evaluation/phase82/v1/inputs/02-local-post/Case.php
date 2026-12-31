<?php
namespace OperationEvidence\Case02;

use Illuminate\Support\Facades\Http;
final class Local {
    public function get($url) { return []; }
    public function post($url) { return []; }
    public function put($url) { return []; }
    public function patch($url) { return []; }
    public function delete($url) { return []; }
}
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $local = new Local();
        return $local->post('https://orders.example.test/v2/orders'); // @s1
    }
}
