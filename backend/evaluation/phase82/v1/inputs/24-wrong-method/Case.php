<?php
namespace OperationEvidence\Case24;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        return Http::withHeader('X-Store-ID', 'store')->put('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
