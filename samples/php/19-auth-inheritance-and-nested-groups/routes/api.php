<?php

declare(strict_types=1);

use App\Http\BillingController;
use App\Http\ConstructorGuardController as GuardCtrl;

$router->group(['prefix' => '/api/v1', 'middleware' => ['AuthTokenMiddleware']], function ($r) use ($user) {
    $role = $user->get('role');
    $r->post('/charges', [BillingController::class, 'charge']);
    $r->group('/admin', function ($admin) {
        $admin->get('/audit', [GuardCtrl::class, 'auditLog']);
    })->middleware('AuditLogMiddleware');
});

$router->get('/status', [BillingController::class, 'publicStatus']);
$router->post('/hooks/inbound', 'App\\Http\\BillingController@charge')->middleware('HmacMiddleware');
