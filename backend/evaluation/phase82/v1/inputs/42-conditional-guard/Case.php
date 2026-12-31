<?php
namespace OperationEvidence\Case42;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if ($flag) {
            if (empty($items)) { return null; } // @g1
        }
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $items]); // @s1
    }
}
