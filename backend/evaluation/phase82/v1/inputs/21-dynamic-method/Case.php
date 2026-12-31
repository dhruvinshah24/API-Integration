<?php
namespace OperationEvidence\Case21;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $verb = $client;
        return Http::$verb('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
