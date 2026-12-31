<?php

declare(strict_types=1);

interface Transport
{
    public function send(string $method, string $url, array $headers = []): int;
}

final class ParcelClient
{
    private const BASE_URL = 'https://dispatch.partner.example/v1';

    public function __construct(private Transport $partner, private Transport $audit)
    {
    }

    public function dispatch(string $depot): int
    {
        $this->audit->send('POST', 'https://audit.example/v1/parcels', ['X-Depot' => $depot]);
        return $this->partner->send('POST', self::BASE_URL . '/parcels');
    }

    public function lookup(string $id, string $depot): int
    {
        return $this->partner->send('GET', self::BASE_URL . '/parcels/' . rawurlencode($id), [
            'X-Depot' => $depot,
        ]);
    }

    public function unusedDispatchHeaders(string $depot): array
    {
        return ['X-Depot' => $depot];
    }
}
