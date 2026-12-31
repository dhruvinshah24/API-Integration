<?php
namespace OperationEvidence\Case36;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $body = ['item' => ['sku' => 'sku-1', 'quantity' => 2]]; // @p1
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', $body); // @s1
    }
}
