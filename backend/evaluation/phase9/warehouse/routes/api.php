<?php
use Illuminate\Support\Facades\Route;
use App\Controllers\OrderController;
use App\Controllers\RefundHook;
Route::post('/purchase', [OrderController::class, 'store']);
Route::post('/refunds', [RefundHook::class, 'receive'])->middleware('signed');
