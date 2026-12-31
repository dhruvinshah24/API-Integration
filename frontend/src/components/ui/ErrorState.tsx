import { ErrorBanner } from "./ErrorBanner";
import { TechnicalDetails } from "./TechnicalDetails";

interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  technicalDetails?: unknown;
}

export function ErrorState({
  title,
  message,
  onRetry,
  technicalDetails,
}: ErrorStateProps) {
  return (
    <div className="ux-error-state" role="region" aria-label={title ?? "Error state"}>
      {title && <div className="ux-error-title">{title}</div>}
      <ErrorBanner message={message} onRetry={onRetry} />
      {technicalDetails !== undefined && (
        <TechnicalDetails
          label="Technical Error Details"
          summary="Collapsed diagnostic payload"
          jsonData={technicalDetails}
          jsonTitle="Error Diagnostics"
        />
      )}
    </div>
  );
}
