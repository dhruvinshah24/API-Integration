<?php
namespace OperationEvidence\Case43;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if (empty($items)) { return null; } // @g1
        $items = [];
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $items]); // @s1
    }
}
