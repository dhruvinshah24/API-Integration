<?php
namespace OperationEvidence\Case37;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $unrelated = ['item' => ['sku' => 'sku-1', 'quantity' => 2]]; // @p1
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $items]); // @s1
    }
}
