"""Actual FT900 release dates from official Census PDF cover pages.

Keep timing metadata raw: observation month and publication date. No trade
prices, weights, forecasts or assumed release lags are calculated here.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
import re

from bs4 import BeautifulSoup
from curl_cffi import requests
import pandas as pd
import pdfplumber

from import_utils import _ensure_utils_import
from produce_sources.common import publish

ARCHIVE = 'https://www.census.gov/foreign-trade/Press-Release/ft900_index.html'


def release_links(html):
    links = {}
    for tag in BeautifulSoup(html, 'html.parser').select('a[href]'):
        url = tag['href']
        match = re.fullmatch(r'https://www.census.gov/foreign-trade/Press-Release/ft900/ft900_(\d{2})(\d{2})\.pdf', url)
        if match and 22<=int(match[1])<=date.today().year % 100 and 1<=int(match[2])<=12:
            links[url] = f'20{match[1]}-{match[2]}-01'
    if not links:
        raise RuntimeError('Census release archive has no supported PDF links')
    return links


def parse_release_date(text):
    compact = re.sub(r'\s+', ' ', text).upper()
    match = re.search(r'FOR RELEASE.{0,180}?((?:JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER) \d{1,2},? 20\d{2})', compact)
    if not match:
        raise RuntimeError('Census PDF release-date header changed')
    return pd.Timestamp(match[1]).strftime('%Y-%m-%d')


def collect():
    def fetch(url):
        response = requests.get(url, impersonate='chrome', timeout=60)
        response.raise_for_status()
        return response
    links = release_links(fetch(ARCHIVE).text)
    def row(item):
        url, month = item
        with pdfplumber.open(BytesIO(fetch(url).content)) as document:
            text = document.pages[0].extract_text()
            try:
                publication = parse_release_date(text)
            except RuntimeError as exc:
                raise RuntimeError(f'{url}: {text[:250]}') from exc
        if publication>date.today().isoformat():
            raise RuntimeError('Unreleased trade report in historical archive')
        return dict(DATE=month,PUBLISHED_DATE=publication,REPORT='FT900',
                    REPORT_YEAR=int(month[:4]),REPORT_MONTH=int(month[5:7]),SOURCE=url)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return pd.DataFrame(list(pool.map(row, links.items()))).sort_values('DATE')


def run():
    return publish(collect(),'US_TRADE_RELEASE_CALENDAR',keys=['DATE','REPORT'],numeric=['REPORT_YEAR','REPORT_MONTH'],source=ARCHIVE,
                   note='Actual publication dates read from official FT900 PDF cover pages, including delayed releases. DATE is the statistical month; PUBLISHED_DATE is the release date. Current trade values may still be revised.')


if __name__=='__main__':
    run()
