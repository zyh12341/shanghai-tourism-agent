def test_lexical_entity_survives_dify_hit_crowding():
    from tools.dify_catalog import DifyCatalog

    dataset = {
        'id': 'd', 'name': 'guides', 'categories': ['guides'], 'documents': {},
        'entities': {
            'G1': {
                'id': 'G1', 'title': '愚园路漫步', 'url': '',
                'index': {'text': '索引001｜G1｜愚园路漫步\n主题：街区漫步', 'document_id': 'x'},
                'blocks': [{'text': '愚园路街区适合散步', 'header': 'G1｜愚园路漫步｜路线总览',
                            'document_id': 'x', 'section': '路线总览'}],
            },
            'G2': {
                'id': 'G2', 'title': '6小时·美食美购02', 'url': '',
                'index': {'text': '索引002｜G2｜6小时·美食美购02\n主题：美食购物\n主要景点：豫园→九曲桥',
                          'document_id': 'y'},
                'blocks': [{'text': '线路从豫园出发，经过九曲桥', 'header': 'G2｜美食美购｜每日行程',
                            'document_id': 'y', 'section': '每日行程'}],
            },
        },
    }
    catalog = DifyCatalog({'datasets': {'d': dataset}})
    # G1 is the only Dify hit; without the separate lexical pool it would be the
    # sole entity returned even though G2 names the requested place.
    rows = catalog.expand('豫园怎么逛比较有意思', 'guides', 'd',
                          dify_entities={'G1': 0}, top_entities=1, max_blocks=1)
    assert {row['entity_id'] for row in rows} == {'G1', 'G2'}
    g2 = [row for row in rows if row['entity_id'] == 'G2']
    assert any('豫园' in row['text'] for row in g2)
    assert {row['layer'] for row in g2} == {'index', 'detail'}


def test_category_filter_keeps_hotels_and_dining_apart():
    from tools.dify_catalog import DifyCatalog

    dataset = {
        'id': 'd', 'name': 'hotels & dining', 'categories': ['dining', 'hotels'], 'documents': {},
        'entities': {
            'C1': {
                'id': 'C1', 'title': '外滩某酒店', 'url': '',
                'index': {'text': '索引001｜C1｜外滩某酒店\n类别：酒店\n地址：中山东一路', 'document_id': 'x'},
                'blocks': [{'text': '酒店设施与地址', 'header': 'C1｜外滩某酒店｜详情',
                            'document_id': 'x', 'section': '详情'}],
            },
            'C2': {
                'id': 'C2', 'title': '外滩某餐厅', 'url': '',
                'index': {'text': '索引002｜C2｜外滩某餐厅\n类别：餐饮\n地址：中山东一路', 'document_id': 'y'},
                'blocks': [{'text': '餐厅招牌菜与地址', 'header': 'C2｜外滩某餐厅｜详情',
                            'document_id': 'y', 'section': '详情'}],
            },
        },
    }
    catalog = DifyCatalog({'datasets': {'d': dataset}})
    hotels = catalog.expand('外滩酒店推荐', 'hotels', 'd', top_entities=2)
    dining = catalog.expand('外滩餐厅推荐', 'dining', 'd', top_entities=2)
    assert {row['entity_id'] for row in hotels} == {'C1'}
    assert {row['entity_id'] for row in dining} == {'C2'}
