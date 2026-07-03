import os
import unittest
from datetime import datetime
from unittest import mock

import hudoc_crawler


class HudocCrawlerIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.itemids_file = 'test_itemids.txt'
        cls.metadata_file = 'test_metadata.jsonl'
        cls.pdf_dir = 'test_pdfs'

    @classmethod
    def tearDownClass(cls):
        for path in [cls.itemids_file, cls.metadata_file]:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        if os.path.isdir(cls.pdf_dir):
            for name in os.listdir(cls.pdf_dir):
                os.remove(os.path.join(cls.pdf_dir, name))
            os.rmdir(cls.pdf_dir)

    def test_list_itemids_and_fetch_metadata(self):
        # Use a small max number of items to keep the test lightweight.
        item_ids = list(hudoc_crawler.iter_item_ids(hudoc_crawler.DEFAULT_QUERY, batch_size=50, max_items=3))
        self.assertGreaterEqual(len(item_ids), 1)
        self.assertLessEqual(len(item_ids), 3)

        hudoc_crawler.write_item_ids(self.itemids_file, item_ids)
        self.assertTrue(os.path.exists(self.itemids_file))

        metadata = [hudoc_crawler.fetch_metadata(itemid) for itemid in item_ids]
        for record in metadata:
            self.assertIsInstance(record, dict)
            self.assertIn('itemid', record)
            self.assertTrue(record['itemid'].startswith('001-'))

        hudoc_crawler.save_jsonl(self.metadata_file, metadata)
        self.assertTrue(os.path.exists(self.metadata_file))

    @mock.patch('hudoc_crawler.urllib.request.urlopen')
    def test_download_pdf_saves_file(self, mock_urlopen):
        itemid = '001-237795'
        mock_response = mock.MagicMock()
        mock_response.getheader.return_value = 'application/pdf'
        mock_response.read.return_value = b'%PDF-1.4 test pdf content'
        mock_response.__enter__.return_value = mock_response
        mock_response.__exit__.return_value = False
        mock_urlopen.return_value = mock_response

        output_path = hudoc_crawler.download_pdf(itemid, self.pdf_dir)
        self.assertTrue(output_path.endswith('.pdf'))
        self.assertTrue(os.path.exists(output_path))
        with open(output_path, 'rb') as fd:
            content = fd.read()
        self.assertTrue(content.startswith(b'%PDF-1.4'))

    def test_download_pdf_accepts_missing_content_type_with_pdf_bytes(self, mock_urlopen=None):
        itemid = '001-237796'
        if mock_urlopen is None:
            self.skipTest('Mock not available')
        mock_response = mock.MagicMock()
        mock_response.getheader.return_value = ''
        mock_response.read.return_value = b'%PDF-1.4 test pdf content'
        mock_response.__enter__.return_value = mock_response
        mock_response.__exit__.return_value = False
        mock_urlopen.return_value = mock_response

        output_path = hudoc_crawler.download_pdf(itemid, self.pdf_dir)
        self.assertTrue(output_path.endswith('.pdf'))
        with open(output_path, 'rb') as fd:
            self.assertTrue(fd.read().startswith(b'%PDF-1.4'))

    @mock.patch('hudoc_crawler.urllib.request.urlopen')
    def test_download_html_accepts_missing_content_type_with_html_bytes(self, mock_urlopen):
        itemid = '001-237797'
        mock_response = mock.MagicMock()
        mock_response.getheader.return_value = ''
        mock_response.status = 200
        mock_response.read.return_value = b'<html><body>Test</body></html>'
        mock_response.__enter__.return_value = mock_response
        mock_response.__exit__.return_value = False
        mock_urlopen.return_value = mock_response

        output_path = hudoc_crawler.download_html(itemid, self.pdf_dir)
        self.assertTrue(output_path.endswith('.html'))
        with open(output_path, 'rb') as fd:
            self.assertIn(b'<html>', fd.read())

    @mock.patch('hudoc_crawler.download_pdf')
    @mock.patch('hudoc_crawler.download_html')
    def test_download_html_with_fallback_uses_pdf(self, mock_download_html, mock_download_pdf):
        itemid = '001-237795'
        mock_download_html.side_effect = ValueError('HTML unavailable')
        mock_download_pdf.return_value = os.path.join(self.pdf_dir, f'{itemid}.pdf')
        ensure_dir = getattr(hudoc_crawler, 'ensure_dir', None)
        if ensure_dir:
            ensure_dir(self.pdf_dir)

        output_path = hudoc_crawler.download_html_with_fallback(itemid, self.pdf_dir)
        mock_download_html.assert_called_once_with(itemid, self.pdf_dir)
        mock_download_pdf.assert_called_once_with(itemid, self.pdf_dir)
        self.assertEqual(output_path, os.path.join(self.pdf_dir, f'{itemid}.pdf'))

    def test_parse_article_references_normalizes_protocol_references(self):
        text = 'Article 8 of the Convention and Article 1 of Protocol No. 1 and Protocol 12 Article 3.'
        refs = hudoc_crawler.parse_article_references(text)
        self.assertIn('Article 8', refs)
        self.assertIn('P1-1', refs)
        self.assertIn('P12-3', refs)

    def test_parse_article_references_supports_ranges(self):
        text = 'Articles 2 to 4 and Article 6 of the Convention.'
        refs = hudoc_crawler.parse_article_references(text)
        self.assertEqual(refs, ['Article 2', 'Article 3', 'Article 4', 'Article 6'])

    def test_parse_article_list_keeps_top_level_articles(self):
        text = '5;5-4;5-2;5-3;6;6-3-b;6-1;41'
        articles = hudoc_crawler.parse_article_list(text)
        self.assertEqual(articles, ['5', '6', '41'])

    def test_parse_article_list_handles_plus_and_protocol(self):
        text = '14+8;P1-1;P1-1-2'
        articles = hudoc_crawler.parse_article_list(text)
        self.assertEqual(articles, ['14', '8', 'P1-1'])

    def test_split_legal_reasoning_returns_segments(self):
        text = 'ALLEGED VIOLATION OF ARTICLE 6 OF THE CONVENTION\n42.The applicant complained...\nALLEGED VIOLATION OF ARTICLE 14 TAKEN IN CONJUNCTION WITH ARTICLES 2 AND 3 OF THE CONVENTION\n50.The applicant also complained...'
        segments = hudoc_crawler.split_legal_reasoning(text)
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0]['heading'], 'ALLEGED VIOLATION OF ARTICLE 6 OF THE CONVENTION')
        self.assertEqual(segments[0]['articles'], ['Article 6'])
        self.assertEqual(segments[1]['heading'], 'ALLEGED VIOLATION OF ARTICLE 14 TAKEN IN CONJUNCTION WITH ARTICLES 2 AND 3 OF THE CONVENTION')
        self.assertEqual(segments[1]['articles'], ['Article 14', 'Article 2', 'Article 3'])

    def test_build_dataset_record_combines_metadata_and_sections(self):
        metadata = {
            'itemid': '001-123456',
            'docname': 'CASE OF P.J. AND R.J. v. SWITZERLAND',
            'judgementdate': '17/09/2024 00:00:00',
            'article': '8;8-1',
            'conclusion': 'Violation of Article 8 - Right to respect for private and family life (Article 8-1 - Respect for private life);No violation of Article 6 - Right to a fair trial',
            'importance': '3',
            'separateopinion': 'TRUE',
        }
        sections = {
            'facts': 'Facts text',
            'relevant_legal_framework': 'Legal framework text',
            'legal_reasoning': 'Legal reasoning text',
            'legal_reasoning_structure': [],
        }
        record = hudoc_crawler.build_dataset_record(metadata, sections)
        self.assertEqual(record['itemid'], '001-123456')
        self.assertEqual(record['name'], 'CASE OF P.J. AND R.J. v. SWITZERLAND')
        self.assertEqual(record['applicants'], ['P.J.', 'R.J.'])
        self.assertEqual(record['defendants'], ['SWITZERLAND'])
        self.assertEqual(record['judgementdate'], '2024-09-17')
        self.assertEqual(record['articles'], ['8'])
        self.assertEqual(record['violations'], ['Article 8'])
        self.assertEqual(record['importance'], '3')
        self.assertTrue(record['separateopinion'])
        self.assertEqual(record['facts'], 'Facts text')
        self.assertEqual(record['relevant_legal_framework'], 'Legal framework text')
        self.assertEqual(record['legal_reasoning'], 'Legal reasoning text')
        self.assertEqual(record['legal_reasoning_structure'], [])

    def test_extract_html_sections_parses_core_headings(self):
        html = '''<html><body>
        <h2>THE FACTS</h2>
        <p>Applicant facts paragraph.</p>
        <h2>RELEVANT LEGAL FRAMEWORK</h2>
        <p>Legal framework paragraph.</p>
        <h2>THE LAW</h2>
        <p>Legal reasoning paragraph one.</p>
        <p>ALLEGED VIOLATION OF ARTICLE 10 OF THE CONVENTION</p>
        <p>Paragraph text.</p>
        </body></html>'''
        sections = hudoc_crawler.extract_html_sections(html)
        self.assertEqual(sections['facts'], 'Applicant facts paragraph.')
        self.assertEqual(sections['relevant_legal_framework'], 'Legal framework paragraph.')
        self.assertIn('Legal reasoning paragraph one.', sections['legal_reasoning'])
        self.assertIn('ALLEGED VIOLATION OF ARTICLE 10 OF THE CONVENTION', sections['legal_reasoning'])

    def test_parse_violation_articles_normalizes_protocol_articles(self):
        """'Article 1 of Protocol No. 1' is P1-1, not Convention Article 1."""
        conclusion = (
            'Violation of Article 1 of Protocol No. 1 - Protection of property '
            '(Article 1 para. 1 of Protocol No. 1 - Peaceful enjoyment of possessions)'
        )
        self.assertEqual(hudoc_crawler.parse_violation_articles(conclusion), ['P1-1'])

    def test_parse_violation_articles_mixes_convention_and_protocol(self):
        conclusion = (
            'Violation of Article 6 - Right to a fair trial;'
            'Violation of Article 1 of Protocol No. 1 - Protection of property;'
            'No violation of Article 13'
        )
        self.assertEqual(
            hudoc_crawler.parse_violation_articles(conclusion),
            ['Article 6', 'P1-1'],
        )

    def test_parse_violation_articles_keeps_existing_behaviour(self):
        conclusion = (
            'Violation of Article 8 - Right to respect for private and family life;'
            'No violation of Article 6 - Right to a fair trial'
        )
        self.assertEqual(hudoc_crawler.parse_violation_articles(conclusion), ['Article 8'])

    def test_normalize_judgement_date_handles_multiple_formats(self):
        self.assertEqual(hudoc_crawler.normalize_judgement_date('14/06/2023 14:10:00'), '2023-06-14')
        self.assertEqual(hudoc_crawler.normalize_judgement_date('2022-03-05T00:00:00'), '2022-03-05')
        self.assertEqual(hudoc_crawler.normalize_judgement_date('05.04.2021'), '2021-04-05')
