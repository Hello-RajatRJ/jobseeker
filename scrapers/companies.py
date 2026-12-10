"""Modular company-specific scrapers for major Mohali IT employers."""

from __future__ import annotations

from scrapers.generic import GenericConfigScraper


class NetSolutionsScraper(GenericConfigScraper):
    """Scraper for Net Solutions (Phase 8B, Mohali)."""


class SmartDataScraper(GenericConfigScraper):
    """Scraper for SmartData Enterprises (IT City / Phase 8B, Mohali)."""


class SignityScraper(GenericConfigScraper):
    """Scraper for Signity Solutions (Phase 8B, Mohali)."""


class ZapbuildScraper(GenericConfigScraper):
    """Scraper for Zapbuild (Phase 8B, Mohali)."""


class BeboScraper(GenericConfigScraper):
    """Scraper for Bebo Technologies (Quark City, Mohali)."""


class SeasiaScraper(GenericConfigScraper):
    """Scraper for Seasia Infotech (Phase 8B, Mohali)."""
