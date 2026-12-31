<?php
namespace OperationEvidence\Case33;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        Http::withHeader('X-Store-ID', 'store')->put('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s2
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', []); // @s1
    }
}
