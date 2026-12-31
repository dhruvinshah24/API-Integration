<?php
namespace OperationEvidence\Case19;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $verb = $flag ? 'post' : 'delete';
        return Http::withHeader('X-Store-ID', 'store')->$verb('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
