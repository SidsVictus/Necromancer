"""Unit tests for embeddings/pipeline.py."""
import pytest
from unittest.mock import MagicMock, patch, PropertyMock
import numpy as np

from necromancer.embeddings.pipeline import (
    EmbeddingPipeline,
    LocalEmbeddingProvider,
    EmbeddingProvider,
)


class TestLocalEmbeddingProvider:
    @patch('necromancer.embeddings.pipeline.SentenceTransformer')
    def test_embed_returns_list_of_lists(self, mock_st):
        mock_model = MagicMock()
        mock_model.encode.return_value = np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]])
        mock_st.return_value = mock_model

        provider = LocalEmbeddingProvider()
        texts = ["hello world", "test embedding"]
        result = provider.embed(texts)
        assert isinstance(result, list)
        assert len(result) == 2

    @patch('necromancer.embeddings.pipeline.SentenceTransformer')
    def test_embed_dimensions(self, mock_st):
        mock_model = MagicMock()
        mock_model.encode.return_value = np.array([[0.1] * 384])
        mock_st.return_value = mock_model

        provider = LocalEmbeddingProvider()
        result = provider.embed(["test"])
        assert len(result[0]) == 384

    @patch('necromancer.embeddings.pipeline.SentenceTransformer')
    def test_embed_empty_list(self, mock_st):
        mock_model = MagicMock()
        mock_model.encode.return_value = np.array([])
        mock_st.return_value = mock_model

        provider = LocalEmbeddingProvider()
        result = provider.embed([])
        assert isinstance(result, list)
        assert len(result) == 0

    @patch('necromancer.embeddings.pipeline.SentenceTransformer')
    def test_dim_property(self, mock_st):
        provider = LocalEmbeddingProvider()
        assert provider.dim == 384


class TestEmbeddingPipeline:
    @patch('necromancer.embeddings.pipeline.chromadb.PersistentClient')
    @patch('necromancer.embeddings.pipeline.LocalEmbeddingProvider')
    def test_pipeline_init_default_provider(self, mock_provider_cls, mock_chroma):
        pipeline = EmbeddingPipeline()
        mock_provider_cls.assert_called_once()

    @patch('necromancer.embeddings.pipeline.chromadb.PersistentClient')
    def test_pipeline_init_custom_provider(self, mock_chroma):
        mock_provider = MagicMock()
        pipeline = EmbeddingPipeline(provider=mock_provider)
        assert pipeline.provider is mock_provider

    @patch('necromancer.embeddings.pipeline.chromadb.PersistentClient')
    @patch('necromancer.embeddings.pipeline.LocalEmbeddingProvider')
    def test_search_calls_embed(self, mock_provider_cls, mock_chroma):
        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1, 0.2, 0.3]]
        mock_collection = MagicMock()
        mock_collection.query.return_value = {
            "ids": [["123"]],
            "metadatas": [{"full_name": "test/repo"}],
            "documents": ["test doc"],
            "distances": [[0.5]],
        }
        mock_chroma.return_value.get_or_create_collection.return_value = mock_collection

        pipeline = EmbeddingPipeline(provider=mock_provider)
        pipeline.collection = mock_collection

        results = pipeline.search("test query", top_k=1)
        assert len(results) == 1
        assert results[0]["id"] == "123"

    @patch('necromancer.embeddings.pipeline.chromadb.PersistentClient')
    @patch('necromancer.embeddings.pipeline.LocalEmbeddingProvider')
    def test_process_batch_empty(self, mock_provider_cls, mock_chroma):
        pipeline = EmbeddingPipeline()
        count = pipeline.process_batch([])
        assert count == 0


class TestEmbeddingProviderNvidia:
    def test_nvidia_provider_init(self):
        with patch('necromancer.embeddings.pipeline.settings') as mock_settings:
            mock_settings.nvidia_api_key = "test-key"
            mock_settings.embedding_model = "test-model"
            mock_settings.embedding_dim = 1024
            provider = EmbeddingProvider()
            assert provider.api_key == "test-key"
            assert provider.model == "test-model"
            assert provider.dim == 1024
