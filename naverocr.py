import requests
import uuid
import time
import json
import sys
from pathlib import Path

def request_ocr(image_file):
	config_path = Path(__file__).resolve().with_name('naverocr.json')
	with config_path.open(encoding='utf-8-sig') as config_file:
		config = json.load(config_file)

	api_url = config['api_url']
	secret_key = config['secret_key']

	try:
		request_json = {
		    'images': [
		        {
		            'format': Path(image_file).suffix.lstrip('.').lower().replace('jpeg', 'jpg'),
		            'name': 'demo'
		        }
		    ],
		    'requestId': str(uuid.uuid4()),
		    'version': 'V2',
		    'timestamp': int(round(time.time() * 1000))
		}

		payload = {'message': json.dumps(request_json).encode('UTF-8')}
		headers = {'X-OCR-SECRET': secret_key}
		with open(image_file, 'rb') as image:
			response = requests.request(
				'POST', api_url, headers=headers, data=payload, files={'file': image}
			)
		return response
	except Exception as ex:
		print(str(ex))

if __name__=="__main__":
	image_file = sys.argv[1] if len(sys.argv) > 1 else 'c:/temp/test-image.jpg'

	response = request_ocr(image_file)
	if response is None:
		raise SystemExit(1)
	response.raise_for_status()
	# 원래 코드는 print(response.text.encode('utf8'))이지만 수정
	for i in response.json()['images'][0]['fields']:
	    text = i['inferText']
	    print(text)
	print(response.text)
