<?php
use Illuminate\Support\Facades\Schedule;
use App\Jobs\SyncStock;
Schedule::job(new SyncStock())->hourly();
