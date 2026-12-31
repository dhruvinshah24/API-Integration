<?php
namespace OperationEvidence\Case18;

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
        $active = $flag ? Http::withHeader('X-Store-ID', 'store') : new Local();
        return $active->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
