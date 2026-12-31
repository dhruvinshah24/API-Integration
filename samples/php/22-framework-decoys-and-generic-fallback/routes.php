<?php

declare(strict_types=1);

$router->get('/custom-health', 'App\Http\Controllers\FakeController@ping');
