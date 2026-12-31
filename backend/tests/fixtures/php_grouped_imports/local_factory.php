<?php

namespace GroupedImportAudit;

use Illuminate\Http\Client\{function Factory};

class Factory
{
    public function withHeader(string $key, string $value): self
    {
        return $this;
    }

    public function post(string $url): array
    {
        return [];
    }
}

class Checkout
{
    public function __construct(private Factory $http) {}

    public function send(): mixed
    {
        return $this->http
            ->withHeader('X-Store-ID', 'local')
            ->post('https://basketpay.test/v1/orders');
    }
}
