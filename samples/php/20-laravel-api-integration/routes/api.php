<?php

declare(strict_types=1);

use App\Http\Controllers\AuditController;
use App\Http\Controllers\OrderController;
use App\Http\Controllers\WebhookController;
use Illuminate\Support\Facades\Route;

Route::prefix('/v1')->middleware(['auth:sanctum'])->group(function () {
    Route::apiResource('orders', OrderController::class);
    Route::post('/webhooks/stripe', WebhookController::class)->middleware('signed');
});

Route::controller(AuditController::class)->prefix('/audit')->group(function () {
    Route::get('/logs', 'index');
});

Route::match(['GET', 'POST'], '/ping', function () {
    return response()->json(['ok' => true], 200);
});
