<?php

declare(strict_types=1);

namespace App\Security;

use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Security\Http\Authenticator\AbstractAuthenticator;

final class ApiKeyAuthenticator extends AbstractAuthenticator
{
    public function supports(Request $request): ?bool
    {
        return $request->headers->has('X-AUTH-TOKEN');
    }

    public function authenticate(Request $request)
    {
        $canary = 'X-API-Key: CANARY_SYMFONY_HDR_222';
        return $request->headers->get('X-AUTH-TOKEN') ?: $canary;
    }
}
