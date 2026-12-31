<?php
namespace OperationEvidence\Case22;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if ($flag) {
            return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
        }
        return null;
    }
}
