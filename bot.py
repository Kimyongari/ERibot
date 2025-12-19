
import discord
import os
from discord.ext import commands
from dotenv import load_dotenv

# LangChain 관련 임포트
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage

# 내가 만든 모듈 임포트 (파일 경로가 맞는지 확인 필요)
# eternal_return 폴더 안에 patchnotefinder.py 파일이 있어야 합니다.
from eternal_return.patchnotefinder import get_pathnote 

# .env 파일에서 환경변수 로드
load_dotenv()

# 환경변수에서 키 가져오기
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix='!', intents=intents)

@bot.event
async def on_ready():
    print(f'로그인 성공: {bot.user}')

@bot.command(name="hi")
async def hi(ctx):
    await ctx.send('hihi')

@bot.command(name="patchnote")
async def patchnote_finder(ctx, *, query,): # (*, query)를 써야 띄어쓰기 포함된 문장을 다 받음
    
    # 1. 사용자에게 처리 중임을 알림
    waiting_msg = await ctx.send("🔍 패치노트를 분석 중입니다... 잠시만 기다려주세요.")
        # 3. LLM 설정 (gpt-4o-mini 사용)
    llm = ChatOpenAI(
        model='gpt-4.1-mini', 
        api_key=OPENAI_API_KEY,
        temperature=0
    )
    try:
        # 2. 패치노트 가져오기
        data = get_pathnote()
        if data['success']:
            context = data['data']
            url = data['url']
            messages = [
                SystemMessage(content="""
                    당신은 이터널 리턴(Eternal Return)의 패치노트를 분석하는 AI 어시스턴트입니다.
                    제공된 [패치노트] 내용을 바탕으로 사용자의 질문에 정확하게 답변하세요.
                    
                    [지침]
                    1. 해당하는 캐릭터나 아이템의 변경사항을 구체적인 수치와 함께 설명하세요.
                    2. 요약하지 말고, 패치노트에 적힌 변경 내용을 상세히 나열하세요.
                    3. 만약 패치노트에 없는 정보를 물었다면, "이번 패치노트에 해당 내용이 존재하지 않습니다."라고 답변하세요.
                    4. 톤앤매너는 친절하고 명확하게 유지하세요.
                    5. 출력양식 외에 다른 말은 하지 마세요.
                    6. 이터널리턴 패치노트와 관련 없는 질문에는 지원되지 않는 기능임을 설명하고, 패치노트에 관련된 질문만 가능함을 친절히 안내하세요.
                    
                    
                            
                                        
                    [이터널리턴 패치노트과 관련 있는 질문에 대한 출력양식]
                    안녕하세요 ! 이번 패치노트에서 변경점을 알려드립니다.
                    <요약하지 않고 사용자의 질문에 해당하는 캐릭터 패치노트의 전문을 작성>
                              
                    [이터널리턴 패치노트와 관련 없는 질문에 대한 출력양식]
                    <지원되지 않는 기능임을 설명>
                    <패치노트에 관련된 질문만 가능함을 친절히 안내>
                    """),
                HumanMessage(content=f"""
                    [패치노트 데이터]
                    {context}

                    [사용자 질문]
                    {query}
                    """)
            ]
        else:
            err_msg = data['err']
            messages = [
                SystemMessage(content = "당신은 오류를 안내하는 역할을 맡고 있습니다. 제시된 오류의 원인을 비개발자 사용자도 이해할 수 있도록 쉽고 간단하게 설명한 뒤, 관리자에게 문의하도록 안내하세요."),
                HumanMessage(content = f"제시된 오류:{err_msg}")
                
            ]
    

                # 4. AI에게 질문하고 응답 받기 (비동기 호출)
        ai_response_msg = await llm.ainvoke(messages)
        final_text = ai_response_msg.content

                # 5. URL 추가 (수정됨)
        if url:
            final_text += f'\n\n🔗 패치노트 바로가기 : {url}'   

        for i in range(0, len(final_text),1900):
            # 5. 결과 전송
            await ctx.send(final_text[i:min(i+1900, len(final_text))])

    except Exception as e:
        await ctx.send(f"❌ 오류가 발생했습니다: {e}")
        print(f"Error: {e}")

# 봇 실행
bot.run(DISCORD_TOKEN)