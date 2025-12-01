# 1. 요즘 IT
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import time
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import pandas as pd
import torch
import numpy as np
from transformers import AutoTokenizer, AutoModel
import kss


MODEL_NAME = "skt/kobert-base-v1"
device = torch.device("cpu")


# 1) 모델 & 토크나이저 로드
print("▶ KoBERT 모델 로드 중...")
tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
model = AutoModel.from_pretrained(MODEL_NAME)
model.to(device)
model.eval()
print("▶ 로드 완료!")

# 2) 한국어 문장 분리
def split_sentences_kor(text: str):
    """
    긴 한국어 텍스트를 문장 단위 리스트로 분리.
    kss를 사용해서 안전하게 문장 분리.
    """
    sentences = kss.split_sentences(text)
    sentences = [s.strip() for s in sentences if s.strip()]
    return sentences


# 3) 문장들을 KoBERT CLS 임베딩으로 변환
def encode_sentences(sentences, batch_size: int = 8, max_length: int = 256):
    """
    문장 리스트 -> CLS 임베딩 (numpy array: [num_sent, hidden_dim])
    """
    all_embeddings = []

    with torch.no_grad():
        for i in range(0, len(sentences), batch_size):
            batch = sentences[i:i+batch_size]

            enc = tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors="pt"
            )

            # 🔍 디버그: input_ids 범위 확인
            ids = enc["input_ids"]
            #print("min id:", ids.min().item(), "max id:", ids.max().item())

            # 🔥 중요: token_type_ids 강제로 제거
            if "token_type_ids" in enc:
                #print("-> token_type_ids 제거")
                enc.pop("token_type_ids")

            enc = {k: v.to(device) for k, v in enc.items()}

            outputs = model(**enc)
            # BERT의 [CLS] 토큰 벡터 사용
            cls_embeddings = outputs.last_hidden_state[:, 0, :]  # [batch, hidden]
            all_embeddings.append(cls_embeddings.cpu().numpy())

    return np.vstack(all_embeddings)  # [num_sent, hidden_dim]


# 4) 코사인 유사도로 중요한 문장 top_k 추출
def summarize_kobert(text: str, top_k: int = 5):
    """
    긴 텍스트를
    1) 문장 분리
    2) 각 문장을 KoBERT로 임베딩
    3) 문장 임베딩 vs 문서 평균 임베딩 코사인 유사도 계산
    4) 유사도가 큰 상위 top_k 문장을 원래 순서대로 뽑기
    """
    sentences = split_sentences_kor(text)

    if len(sentences) == 0:
        return "", []

    # 문장 수가 top_k보다 적으면 그냥 전체 반환
    if len(sentences) <= top_k:
        summary = " ".join(sentences)
        return summary, sentences

    print(f"▶ 문장 개수: {len(sentences)}개")
    sent_embs = encode_sentences(sentences)  # [N, D]

    # 문서 임베딩 = 문장 임베딩 평균
    doc_emb = sent_embs.mean(axis=0, keepdims=True)  # [1, D]

    # L2 정규화 후 코사인 유사도 계산
    def l2norm(x, axis):
        return x / (np.linalg.norm(x, axis=axis, keepdims=True) + 1e-8)

    sent_norm = l2norm(sent_embs, axis=1)  # [N, D]
    doc_norm = l2norm(doc_emb, axis=1)     # [1, D]

    sims = (sent_norm @ doc_norm.T).squeeze(1)  # [N]

    # 유사도 높은 상위 top_k 문장 인덱스
    top_idx = sims.argsort()[::-1][:top_k]
    # 문서 원래 순서 유지 (요약문이 자연스럽게 읽히도록)
    top_idx_sorted = sorted(top_idx)

    summary_sentences = [sentences[i] for i in top_idx_sorted]
    summary_text = " ".join(summary_sentences)

    return summary_text, summary_sentences

def crawl_news():
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    driver = webdriver.Chrome(options=options)

    provider = "yozmIT"
    url = "https://yozm.wishket.com/magazine/list/new/"
    driver.get(url)
    wait = WebDriverWait(driver, 10)

    # 페이지 로딩 기다리기 (적당한 상위 엘리먼트 기준으로)
    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "article")))

    articles = driver.find_elements(By.CSS_SELECTOR, "article")

    results = []

    for art in articles:
        try:
            # 이 article 안에 '1일 전'이 있는지 확인
            date_el = art.find_element(
                By.XPATH,
                ".//span[contains(normalize-space(.), '1일 전')]"
            )
        except:
            # 이 카드에는 '1일 전'이 없음 → 스킵
            continue

        # 제목
        title_el = art.find_element(By.TAG_NAME, "h3")
        title = title_el.text.strip()

        # 날짜 (여기서는 '1일 전'일 것)
        date_text = date_el.text.strip()

        # 링크 (카드 전체를 감싸는 a 태그)
        link_el = art.find_element(
            By.XPATH,
            ".//a[@data-testid='contentsItem-item-link']"
        )
        href = link_el.get_attribute("href")

        thumbnail_url = None
        try:
            # column 스타일 카드에 해당
            img_el = art.find_element(
                By.XPATH,
                ".//div[@data-testid='article-column-item--image']//img"
            )
            thumbnail_url = img_el.get_attribute("src")
        except Exception:
            # 위 구조가 없다면, 카드 안의 object-cover 이미지를 fallback으로 사용
            try:
                img_el = art.find_element(
                    By.XPATH,
                    ".//img[contains(@class, 'object-cover')]"
                )
                thumbnail_url = img_el.get_attribute("src")
            except Exception:
                thumbnail_url = None  # 정말 없으면 None

        results.append({
            "title": title,
            "date": date_text,
            "link": href,
            "provider" : provider,
            'thumbnail_url' : thumbnail_url

        })

    print(results)
    detail_results = []

    for item in results:   # list_results는 앞에서 모아둔 {link, thumbnail, ...}
        driver.get(item["link"])
        def parse_article_detail(driver, timeout=15):
            data = {}
            local_wait = WebDriverWait(driver, timeout)

            # 1) 제목
            # <h1 class="... typo-title3 desktop:typo-title2">...</h1>
            title_el = driver.find_element(
                By.CSS_SELECTOR,
                "h1.typo-title3, h1.typo-title2"
            )
            data["title"] = title_el.text.strip()

            # 2) 글쓴이 (작성자)
            # <span ... data-testid="contents-author-name">FEConf</span>
            author_el = driver.find_element(
                By.CSS_SELECTOR,
                "span[data-testid='contents-author-name']"
            )
            data["author"] = author_el.text.strip()

            # 3) 게시 날짜 (상대 시간: '1일 전')
            # <span class="... typo-body2 ...">1일 전</span>
            date_el = driver.find_element(
                By.XPATH,
                "//span[contains(@class, 'typo-body2') and contains(normalize-space(.), '일 전')]"
            )
            data["posted_at"] = date_el.text.strip()   # 예: '1일 전'

            # 4) 카테고리
            # <a data-testid="category-link" ...><span ...>개발</span></a>
            category_el = driver.find_element(
                By.CSS_SELECTOR,
                "a[data-testid='category-link'] span"
            )
            data["category"] = category_el.text.strip()   # 예: '개발'

            # 5) 본문 내용
            # <section id="article-detail-wrapper"> ... 여기 안의 p, h3, h4, blockquote 등 전체 텍스트
            content_section = wait.until(EC.presence_of_element_located((
                By.CSS_SELECTOR,
                "section#article-detail-wrapper"
            )))

            # 👉 문단 개수 너무 빡빡하게 보지 말고, 실패해도 그냥 진행
            try:
                local_wait.until(
                    lambda d: len(
                        d.find_elements(
                            By.CSS_SELECTOR,
                            "section#article-detail-wrapper p.typo-contents2"
                        )
                    ) >= 1     # 최소 1개만 나오면 통과
                )
            except TimeoutException:
                # 문단이 적거나 늦게 떠도 그냥 현재 있는 것만 긁고 넘어가기
                pass

            paragraph_els = content_section.find_elements(
            By.XPATH,
            ".//p | .//h3 | .//h4 | .//blockquote"
            )

            paragraphs = [el.text.strip() for el in paragraph_els if el.text.strip()]

            # 섹션 안의 모든 텍스트를 줄바꿈 포함해서 가져오기
            full_text = content_section.text.strip()
            data["content_raw"] = full_text

            data["content_paragraphs"] = paragraphs

            data["content_raw"] = "\n\n".join(paragraphs)

            return data
        try:
            article_data = parse_article_detail(driver, timeout=15)
        except TimeoutException:
            print("[WARN] 본문 로딩 실패, 스킵:", item["link"])
            continue
        except Exception as e:
            print("[ERROR] 예기치 못한 에러, 스킵:", item["link"], e)
            continue

        detail_results.append({
            "url": item["link"],
            "title": article_data["title"],
            "author": article_data["author"],
            "posted_at": article_data["posted_at"],
            "category": article_data["category"],
            "content": article_data["content_raw"],  # 나중에 요약 모델에 넣을 원문
            "thumbnail_url": item["thumbnail_url"],
            "provider" : item["provider"]
        })
    driver.quit()

    # KoBERT 요약
    for article in detail_results:
        text = article.get("content", "")
        if not text:
            article["summary"] = ""
            continue
        summary, _ = summarize_kobert(text, top_k=7)
        article["summary"] = summary

    return detail_results


if __name__ == "__main__":
    data = crawl_news()
    df = pd.DataFrame(data)
    df.to_json(
        "news_output.json",
        orient="records",
        force_ascii=False,
        indent=2,
    )
    print("news_output.json 저장 완료!")

    # 3) CSV / JSON 저장
    df.to_json(
        "news_output.json",
        orient="records",
        force_ascii=False,
        indent=2,
    )

    print("news_output.json 저장 완료!")