<?php

declare(strict_types=1);

namespace App\Controller;

use Symfony\Bundle\FrameworkBundle\Controller\AbstractController;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\Routing\Attribute\Route;

#[Route('/api/webhooks/bank', name: 'webhook_bank', methods: ['POST'])]
final class WebhookInvokeController extends AbstractController
{
    public function __invoke(): JsonResponse
    {
        throw $this->createAccessDeniedException('Invalid bank signature');
    }
}
