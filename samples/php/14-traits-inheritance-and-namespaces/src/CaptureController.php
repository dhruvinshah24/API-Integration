<?php

declare(strict_types=1);

namespace App\Traits {
    trait BearerAuthTrait
    {
        protected function requireBearer(): void
        {
            $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
            if (!str_starts_with($hdr, 'Bearer ')) {
                http_response_code(401);
                exit;
            }
        }
    }

    interface BillingGatewayInterface
    {
        public function capture(int $amount): array;
    }

    abstract class BaseJsonController
    {
        protected function respondError(object $response, string $msg): object
        {
            echo json_encode(['ok' => false, 'error' => $msg]);
            return $response->withStatus(422)->withHeader('Content-Type', 'application/json');
        }
    }
}

namespace App\Api {
    use App\Traits\BaseJsonController;
    use App\Traits\BearerAuthTrait;
    use App\Traits\BillingGatewayInterface;

    final class CaptureController extends BaseJsonController implements BillingGatewayInterface
    {
        use BearerAuthTrait;

        public function __construct(private BillingGatewayInterface $gateway)
        {
        }

        #[Route('/api/v3/capture', methods: ['POST'])]
        public function capture(int $amount): array
        {
            $this->requireBearer();
            return $this->gateway->capture($amount);
        }
    }
}
