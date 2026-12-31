<?php
namespace OperationEvidence\Case40;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if ($flag) {
            if (empty($items)) { return null; } // @g1
            return null;
        }
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $items]); // @s1
    }
}
