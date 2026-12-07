"""Public facade for IPS position debiasing, shifted LogSumExp calibration, and Helmholtz OOD rejection."""

from .contracts import (
    CalibratedCandidate,
    CalibrationConfig,
    CalibrationResult,
    IpsCandidateInput,
)
from .service import (
    OrchidIpsCalibratorService,
    compute_ece,
    helmholtz_free_energy,
    stable_logsumexp,
    stable_softmax,
)

__all__ = [
    "CalibratedCandidate",
    "CalibrationConfig",
    "CalibrationResult",
    "IpsCandidateInput",
    "OrchidIpsCalibratorService",
    "compute_ece",
    "helmholtz_free_energy",
    "stable_logsumexp",
    "stable_softmax",
]
