<?php
namespace OperationEvidence\Case05;

use Illuminate\Support\Facades\Http;
use GuzzleHttp\Client;
final class Entry {
    public function run() {
        $client = new Client();
        return $client->request('POST', 'https://orders.example.test/v2/orders', ['headers' => ['X-Store-ID' => 'store'], 'json' => ['item' => ['sku' => 'sku-1', 'quantity' => 2]]]); // @s1
    }
}
