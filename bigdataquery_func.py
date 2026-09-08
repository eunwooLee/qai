import os
import io
import sys
import bigdataquery as bdq
from dotenv import load_dotenv
import asyncio

def bdq_login():
    load_dotenv()
    id=os.getenv("KNOX_ID")
    pwd=os.getenv("KNOX_PASSWORD")
    account_info = io.StringIO(f'{id}\n{pwd}')
    sys.stdin = account_info
    bdq.login()
    account_info.close()
    sys.stdin = sys.stdin
    print("login done")




async def bdq_getData(sql_query,convert_type=False):

    mode_flag = os.getenv('stage', 'dev')
    print('Bigdataquery mode : ', mode_flag)
    if mode_flag == 'dev':
        df = await asyncio.to_thread(bdq.getData, sql_query, convert_type=convert_type)
    else:
        df = await asyncio.to_thread(bdq.getData, sql_query, convert_type=convert_type, user_name='f1')

    return df
