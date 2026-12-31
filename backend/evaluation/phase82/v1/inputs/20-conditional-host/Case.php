<?php
namespace OperationEvidence\Case20;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if ($flag) { $url = 'https://orders.example.test/v2/orders'; } else { $url = 'https://backup.example.test/v2/orders'; }
        return Http::withHeader('X-Store-ID', 'store')->post($url, ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
