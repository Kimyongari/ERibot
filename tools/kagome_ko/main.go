// kagome-ko: 한국어 형태소 분석기(kagome v2 + kagome-dict-ko, mecab-ko-dic 2.1.1 기반)를 상주 프로세스로 띄웁니다.
//
//	kagome-ko [-udict 사용자사전.csv]
//
// 입력: 한 줄에 문장 하나(표준 입력). 출력: 같은 순서로 한 줄씩, 형태소를 탭으로 구분하고
// 각 형태소는 "표면형 US 품사 US 표현"(US = \x1f, 표현 안에 '/'가 들어 있어서 다른 구분자를 씀).
// 표현은 mecab-ko-dic의 8번째 자질(활용형의 원형, 복합명사의 구성, 예: 가/VV/*+았/EP/*)이고 없으면 '*'.
// 사용자 사전(kagome 형식: 표면형,분할,읽기,품사)으로 게임 용어·고유명사가 잘게 쪼개지지 않게 합니다.
// 파이썬 쪽(erbot.graph.morph)이 품사로 걸러 BM25 토큰으로 씁니다.
package main

import (
	"bufio"
	"flag"
	"os"
	"strings"

	ko "github.com/ikawaha/kagome-dict-ko"
	"github.com/ikawaha/kagome-dict/dict"
	"github.com/ikawaha/kagome/v2/tokenizer"
)

func main() {
	udict := flag.String("udict", "", "사용자 사전 CSV 경로")
	flag.Parse()
	opts := []tokenizer.Option{tokenizer.OmitBosEos()}
	if *udict != "" {
		records, err := dict.NewUserDicRecords(mustOpen(*udict))
		if err != nil {
			panic(err)
		}
		u, err := records.NewUserDict()
		if err != nil {
			panic(err)
		}
		opts = append(opts, tokenizer.UserDict(u))
	}
	t, err := tokenizer.New(ko.Dict(), opts...)
	if err != nil {
		panic(err)
	}
	in := bufio.NewScanner(os.Stdin)
	in.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	out := bufio.NewWriter(os.Stdout)
	for in.Scan() {
		var parts []string
		for _, tok := range t.Analyze(in.Text(), tokenizer.Normal) {
			surface := strings.TrimSpace(tok.Surface)
			if tok.Class == tokenizer.DUMMY || surface == "" {
				continue
			}
			pos, expr := "*", "*"
			f := tok.Features()
			if len(f) > 0 {
				pos = f[0]
			}
			if len(f) > 7 {
				expr = f[7]
			}
			if tok.Class == tokenizer.USER {
				pos = "NNP"
			}
			parts = append(parts, surface+"\x1f"+pos+"\x1f"+expr)
		}
		out.WriteString(strings.Join(parts, "\t"))
		out.WriteString("\n")
		out.Flush()
	}
}

func mustOpen(path string) *os.File {
	f, err := os.Open(path)
	if err != nil {
		panic(err)
	}
	return f
}
