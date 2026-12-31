<?php
namespace OperationEvidence\Case03;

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
        $local->get('https://orders.example.test/v2/orders'); // @s1
        (new Local())->put('https://orders.example.test/v2/orders'); // @s2
        (new Local())->patch('https://orders.example.test/v2/orders'); // @s3
        return (new Local())->delete('https://orders.example.test/v2/orders'); // @s4
    }
}
