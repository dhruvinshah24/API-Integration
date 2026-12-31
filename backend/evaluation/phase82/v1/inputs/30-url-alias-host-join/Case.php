<?php
namespace OperationEvidence\Case30;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if ($flag) { $host = 'https://backup.example.test'; } else { $host = 'https://orders.example.test'; }
        $alias = rtrim($host, '/');
        return Http::withHeader('X-Store-ID', 'store')->post($alias . '/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
