from kanak.telegram_map import filename_sku, map_media_records, normalize_sku, parse_product_label


def row(mid, text='', filename='', kind='document_image', has_media='True', sku_mime='image/jpeg', size='100', grouped_id=''):
    return {
        'source_chat_id': '123', 'source_chat_title': 'kanak products', 'history_source': 'legacy',
        'message_id': str(mid), 'date': f'2026-01-01T00:00:{mid:02d}+00:00',
        'message_kind': kind, 'media_container': 'document' if has_media == 'True' else 'none',
        'text': text, 'has_media': has_media, 'filename': filename,
        'mime_type': sku_mime, 'size_bytes': size, 'width': '4592', 'height': '3448',
        'duration_seconds': '45' if sku_mime.startswith('video') else '', 'grouped_id': grouped_id,
        'group_size': '2' if grouped_id else '',
    }


def test_label_parser_accepts_two_digit_skus_and_rejects_notes():
    parsed = parse_product_label('RED CORAL , 02')
    assert parsed and parsed['product_type'] == 'RED CORAL' and parsed['sku_raw'] == '02'
    assert parse_product_label('FIROZA (TURQOISE) , 2443')['sku_norm'] == '2443'
    assert parse_product_label('some stones are white sapphire codes 218, 201 ... these stones are white sapphire') is None
    assert parse_product_label('.') is None


def test_filename_sku_handles_products_posted_as_documents():
    assert filename_sku('1698...JPG') == '1698'
    assert filename_sku('1698..MP4') == '1698'
    assert filename_sku('02.JPG') == '02'
    assert filename_sku('photo_final.jpg') == ''
    assert normalize_sku('00002443') == normalize_sku('2443')


def test_three_media_files_match_standalone_label_by_filename():
    rows = [
        row(1, text='firoza, 1698', has_media='False', kind='text_only', sku_mime=''),
        row(2, filename='1698...JPG', sku_mime='image/jpeg'),
        row(3, filename='1698..MP4', kind='document_video', sku_mime='video/mp4'),
        row(4, filename='1698.JPG', grouped_id='98765432123456789', sku_mime='image/jpeg'),
        row(5, text='firoza, 1699', has_media='False', kind='text_only', sku_mime=''),
        row(6, filename='1699.JPG', sku_mime='image/jpeg'),
    ]
    items, groups, summary, _corrections = map_media_records(rows)
    assert [x['assignment_status'] for x in items] == [
        'high_sequence_filename_agreement', 'high_sequence_filename_agreement', 'high_sequence_filename_agreement', 'high_sequence_filename_agreement'
    ]
    assert len(groups) == 2
    g = {x['sku_norm']: x for x in groups}
    assert g['1698']['media_count'] == 3
    assert g['1698']['image_count'] == 2 and g['1698']['video_count'] == 1
    assert summary['sku_groups'] == 2


def test_caption_filename_agreement_and_conflicts_are_distinguished():
    rows = [
        row(1, text='RED CORAL , 02', filename='02.JPG', sku_mime='image/jpeg'),
        row(2, text='STAR RUBY, 2347', filename='2348.JPG', sku_mime='image/jpeg'),
    ]
    items, groups, _summary, _corrections = map_media_records(rows)
    assert items[0]['assignment_status'] == 'high_caption_filename_agreement'
    assert items[1]['assignment_status'] == 'review_caption_filename_conflict'


def test_correction_message_closes_previous_block():
    rows = [
        row(1, text='firoza, 1698', has_media='False', kind='text_only', sku_mime=''),
        row(2, filename='1698.JPG', sku_mime='image/jpeg'),
        row(3, text='Some stones are white sapphire: codes 218, 201 and 164 are white sapphire', has_media='False', kind='text_only', sku_mime=''),
        row(4, filename='218.JPG', sku_mime='image/jpeg'),
    ]
    items, _groups, _summary, _corrections = map_media_records(rows)
    assert items[0]['proposed_sku_norm'] == '1698'
    assert items[1]['proposed_sku_norm'] == '218'
    assert items[1]['assignment_status'] == 'medium_filename_only_candidate'


def test_correction_note_becomes_category_override_not_product_label():
    from kanak.telegram_map import parse_correction_note
    note = ('some stones are white sapphire......jinko maine yellow sapphire likha hai... '
            'code numbers are......218 , 201, 164 , 170 , 224 , 188 , 461 , 208 , 168 , '
            '277 , 175 , 254 , 363 , 237 , 260 , 217 , 200 , ye sare stones white sapphire hai...')
    correction = parse_correction_note(note)
    assert correction is not None
    assert correction['override_product_type'] == 'WHITE SAPPHIRE'
    assert correction['sku_values_norm'] == ['218', '201', '164', '170', '224', '188', '461', '208', '168', '277', '175', '254', '363', '237', '260', '217', '200']
    assert parse_product_label(note) is None


def test_correction_override_marks_affected_sku_for_review():
    from kanak.telegram_map import parse_correction_note
    note = ('some stones are white sapphire......jinko maine yellow sapphire likha hai... '
            'code numbers are......218 , 201, 164 , 170 , 224 , 188 , 461 , 208 , 168 , '
            '277 , 175 , 254 , 363 , 237 , 260 , 217 , 200 , ye sare stones white sapphire hai...')
    rows = [
        row(1, text=note, has_media='False', kind='text_only', sku_mime=''),
        row(2, text='YELLOW SAPPHIRE, 218', filename='218.JPG', sku_mime='image/jpeg'),
    ]
    items, groups, summary, _corrections = map_media_records(rows)
    assert len(items) == 1
    assert items[0]['correction_override_product_type'] == 'WHITE SAPPHIRE'
    assert len(groups) == 1
    assert groups[0]['group_status'] == 'review_correction_override'
    assert summary['correction_note_messages'] == 1


def test_catalogue_cross_check_flags_duplicate_normalized_skus(tmp_path):
    import csv
    from kanak.telegram_map import read_catalogue_index
    catalog = tmp_path / 'catalog.csv'
    with catalog.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=['Handle', 'Title', 'Variant SKU', 'Type'])
        writer.writeheader()
        writer.writerow({'Handle': 'a', 'Title': 'Gem A', 'Variant SKU': "'00002443", 'Type': 'Firoza'})
        writer.writerow({'Handle': 'b', 'Title': 'Gem B', 'Variant SKU': '2443', 'Type': 'Turquoise'})
    index = read_catalogue_index(catalog)
    assert len(index['2443']) == 2
    rows = [row(1, text='FIROZA, 2443', filename='2443.JPG', sku_mime='image/jpeg')]
    _items, groups, summary, _corrections = map_media_records(rows, index)
    assert groups[0]['catalogue_match_status'] == 'catalogue_sku_conflict'
    assert groups[0]['group_status'] == 'review_catalogue_sku_conflict'
    assert summary['groups_with_catalogue_sku_conflict'] == 1
