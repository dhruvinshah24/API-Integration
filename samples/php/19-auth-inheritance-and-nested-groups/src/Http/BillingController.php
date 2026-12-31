<?php

declare(strict_types=1);

namespace App\Http;

final class BillingController extends BaseAuthController
{
    public function charge(): string
    {
        $this->requireBearer();
        if (empty($_POST['amount'])) {
            return $this->respondError(422, 'Missing amount');
        }
        http_response_code(201);
        return json_encode(['status' => 'charged'], JSON_THROW_ON_ERROR);
    }

    public function publicStatus(): string
    {
        http_response_code(200);
        return json_encode(['status' => 'ok'], JSON_THROW_ON_ERROR);
    }
}
