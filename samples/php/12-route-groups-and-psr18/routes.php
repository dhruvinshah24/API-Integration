<?php

declare(strict_types=1);

namespace App\Routing;

use App\Http\PayoutController as PayoutCtrl;

const API_PREFIX = '/api/v2';

$router->group('/api/v1', function ($r): void {
    $r->map(['GET', 'POST'], '/webhooks', [PayoutCtrl::class, 'handleWebhook']);
});

$router->get(API_PREFIX . '/payouts', [PayoutCtrl::class, 'listPayouts']);
$router->post('/api/v2/charges', ChargeAction::class);
