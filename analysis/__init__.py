"""
Analysis package public interface
"""
from .compare import build_feature_matrix, extract_structured_features

__all__ = [
    "build_feature_matrix",
    "extract_structured_features",
]