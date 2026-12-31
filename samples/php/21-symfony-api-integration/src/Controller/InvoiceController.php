<?php

declare(strict_types=1);

namespace App\Controller;

use App\Contract\SettlementInterface;
use App\Dto\CreateInvoiceDto;
use App\Entity\Invoice;
use App\Repository\InvoiceRepository;
use Symfony\Bundle\FrameworkBundle\Controller\AbstractController;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\IsGranted;

final class InvoiceController extends AbstractController
{
    public function __construct(
        private readonly InvoiceRepository $repo,
        private readonly SettlementInterface $settlement,
    ) {
    }

    #[Route('/api/invoices', name: 'invoice_create', methods: ['POST'])]
    public function create(#[MapRequestPayload] CreateInvoiceDto $dto): JsonResponse
    {
        if ($dto->amountCents <= 0) {
            return $this->json(['error' => 'invalid_amount'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }
        $inv = new Invoice();
        $this->repo->save($inv);
        $this->settlement->settle($dto->amountCents);
        return $this->json(['status' => 'created'], Response::HTTP_CREATED);
    }

    #[Route('/api/admin/export', name: 'admin_export', methods: ['GET'])]
    #[IsGranted('ROLE_SUPER_ADMIN')]
    public function export(): JsonResponse
    {
        return $this->json(['rows' => []], Response::HTTP_OK);
    }

    #[Route('/health', name: 'health_ping', methods: ['GET'])]
    public function publicPing(): JsonResponse
    {
        return $this->json(['ok' => true], Response::HTTP_OK);
    }
}
