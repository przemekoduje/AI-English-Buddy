# -*- coding: utf-8 -*-
import os
import time
import base64
from dotenv import load_dotenv # Upewnij się, że to jest na górze!
from flask import Flask, request, jsonify, Response, send_file
from flask_cors import CORS
import io
import queue
import threading
import asyncio
import edge_tts
import firebase_admin
from firebase_admin import credentials, firestore, auth as fb_auth
import hashlib
import hmac
import smtplib
from concurrent.futures import ThreadPoolExecutor
from email.mime.text import MIMEText
import random
import json
import re
import urllib.parse
from datetime import datetime, timedelta
import stripe

import requests
from openai import OpenAI

backend_dir = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(backend_dir, ".env"))
load_dotenv()

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})

# Inicjalizacja Firebase Admin SDK
# Obsługa zmiennej środowiskowej na potrzeby wdrożenia chmurowego
try:
    firebase_creds_json = os.getenv("FIREBASE_CREDENTIALS_JSON")
    if firebase_creds_json:
        import json
        firebase_creds = json.loads(firebase_creds_json)
        cred = credentials.Certificate(firebase_creds)
        print("Firebase: Używam poświadczeń ze zmiennej środowiskowej FIREBASE_CREDENTIALS_JSON.")
    else:
        service_account_file = "firebase_service_account.json"
        if not os.path.exists(service_account_file):
            alt_file = os.path.join(backend_dir, "firebase_service_account.json")
            if os.path.exists(alt_file):
                service_account_file = alt_file
        cred = credentials.Certificate(service_account_file)
        print(f"Firebase: Używam pliku {service_account_file}.")
        
    firebase_admin.initialize_app(cred)
    db = firestore.client() # Klient Firestore
    print("Firebase zainicjalizowany pomyślnie.")
except Exception as e:
    print(f"Błąd inicjalizacji Firebase: {e}. Uruchamianie lokalnej bazy danych (mock).")
    import uuid
    from datetime import datetime

    class MockDocumentSnapshot:
        def __init__(self, doc_id, data):
            self.id = doc_id
            self._data = data
            self.exists = data is not None

        def to_dict(self):
            return self._data

    class MockDocumentReference:
        def __init__(self, collection_path, doc_id, mock_db):
            self.collection_path = collection_path
            self.id = doc_id
            self.mock_db = mock_db

        def get(self):
            data = self.mock_db.read_doc(self.collection_path, self.id)
            return MockDocumentSnapshot(self.id, data)

        def set(self, data, merge=False):
            if merge and self.mock_db.read_doc(self.collection_path, self.id):
                self.mock_db.update_doc(self.collection_path, self.id, data)
            else:
                self.mock_db.write_doc(self.collection_path, self.id, data)

        def update(self, data):
            self.mock_db.update_doc(self.collection_path, self.id, data)

        def delete(self):
            self.mock_db.delete_doc(self.collection_path, self.id)

    class MockQuery:
        def __init__(self, collection_path, mock_db, filters=None, limit_val=None):
            self.collection_path = collection_path
            self.mock_db = mock_db
            self.filters = filters or []
            self.limit_val = limit_val

        def where(self, field, op, val):
            new_filters = list(self.filters)
            new_filters.append((field, op, val))
            return MockQuery(self.collection_path, self.mock_db, new_filters, self.limit_val)

        def limit(self, val):
            return MockQuery(self.collection_path, self.mock_db, self.filters, val)

        def stream(self):
            docs = self.mock_db.get_collection_docs(self.collection_path)
            matching = []
            for doc_id, data in docs.items():
                match = True
                for field, op, val in self.filters:
                    field_val = data.get(field)
                    if op == '==':
                        if field_val != val:
                            match = False
                            break
                    elif op == 'in':
                        if (val is None) or (field_val not in val):
                            match = False
                            break
                if match:
                    matching.append(MockDocumentSnapshot(doc_id, data))
            
            if self.limit_val is not None:
                matching = matching[:self.limit_val]
            return matching

        def get(self):
            return self.stream()

    class MockCollectionReference:
        def __init__(self, collection_path, mock_db):
            self.collection_path = collection_path
            self.mock_db = mock_db

        def document(self, doc_id):
            return MockDocumentReference(self.collection_path, doc_id, self.mock_db)

        def add(self, data):
            doc_id = str(uuid.uuid4())
            self.mock_db.write_doc(self.collection_path, doc_id, data)
            return None, MockDocumentReference(self.collection_path, doc_id, self.mock_db)

        def where(self, field, op, val):
            return MockQuery(self.collection_path, self.mock_db).where(field, op, val)

        def limit(self, val):
            return MockQuery(self.collection_path, self.mock_db).limit(val)

        def stream(self):
            return MockQuery(self.collection_path, self.mock_db).stream()

        def get(self):
            return self.stream()

    class MockFirestoreClient:
        def __init__(self, filepath=None):
            if filepath is None:
                filepath = os.getenv("MOCK_DB_PATH")
            if filepath is None:
                if os.getenv("K_SERVICE") or os.name == 'posix':
                    filepath = "/tmp/mock_db.json"
                else:
                    filepath = "mock_db.json"
            self.filepath = filepath
            self._data = {}
            self.load()

        def load(self):
            if os.path.exists(self.filepath):
                try:
                    with open(self.filepath, 'r', encoding='utf-8') as f:
                        self._data = json.load(f)
                except Exception:
                    self._data = {}
            else:
                self._data = {}

        def save(self):
            try:
                with open(self.filepath, 'w', encoding='utf-8') as f:
                    json.dump(self._data, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print("Failed to save mock database:", e)

        def collection(self, name):
            return MockCollectionReference(name, self)

        def get_collection_docs(self, collection):
            return self._data.get(collection, {})

        def read_doc(self, collection, doc_id):
            return self._data.get(collection, {}).get(doc_id)

        def write_doc(self, collection, doc_id, data):
            if collection not in self._data:
                self._data[collection] = {}
            serializable_data = {}
            for k, v in data.items():
                if v == firestore.SERVER_TIMESTAMP or str(v) == 'SentinelValues.SERVER_TIMESTAMP' or v is None or 'SERVER_TIMESTAMP' in str(v):
                    serializable_data[k] = datetime.utcnow().isoformat() + 'Z'
                elif hasattr(v, 'isoformat'):
                    serializable_data[k] = v.isoformat()
                else:
                    serializable_data[k] = v
            self._data[collection][doc_id] = serializable_data
            self.save()

        def update_doc(self, collection, doc_id, data):
            if collection in self._data and doc_id in self._data[collection]:
                for k, v in data.items():
                    if v == firestore.SERVER_TIMESTAMP or str(v) == 'SentinelValues.SERVER_TIMESTAMP' or v is None or 'SERVER_TIMESTAMP' in str(v):
                        self._data[collection][doc_id][k] = datetime.utcnow().isoformat() + 'Z'
                    elif hasattr(v, 'isoformat'):
                        self._data[collection][doc_id][k] = v.isoformat()
                    else:
                        self._data[collection][doc_id][k] = v
                self.save()

        def delete_doc(self, collection, doc_id):
            if collection in self._data and doc_id in self._data[collection]:
                del self._data[collection][doc_id]
                self.save()

    db = MockFirestoreClient()

# Definiowanie mocka AI
MOCK_TRANSLATIONS = {
    "technology": "technologia",
    "future": "przyszłość",
    "science": "nauka",
    "history": "historia",
    "fantasy": "fantastyka",
    "mystery": "tajemnica",
    "adventure": "przygoda",
    "discovery": "odkrycie",
    "innovation": "innowacja",
    "nature": "natura",
    "space": "kosmos",
    "ai": "sztuczna inteligencja",
    "biography": "biografia",
    "business": "biznes",
    "psychology": "psychologia",
    "art": "sztuka",
    "music": "muzyka",
    "travel": "podróże",
    "hello": "witaj",
    "world": "świat",
    "book": "książka",
    "school": "szkoła",
    "teacher": "nauczyciel",
    "student": "uczeń",
    "english": "angielski"
}

def generate_mock_ai_content(user_prompt, system_prompt=""):
    import re
    import json
    
    user_prompt_lower = user_prompt.lower()
    
    # Translation Mock
    if "translate" in system_prompt.lower() or "translator" in system_prompt.lower() or "translate" in user_prompt_lower:
        return "mock_base_word, mock_synonym\nTo jest mockowane testowe tłumaczenie całego zdania."

    # Joke Explanation Mock
    if "stand-up" in user_prompt_lower or "explain-joke" in user_prompt_lower or "wyjaśnij poniższy fragment ze stand-upu" in user_prompt_lower:
        if "target" in user_prompt_lower or "hoarder" in user_prompt_lower or "boyfriend" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "Jestem w związku. Układa się dobrze, ale myślę, że mój chłopak po kryjomu chomikuje torby z Targetu...",
                "cultural_context": "Target to popularna w USA sieć wielobranżowych supermarketów. Charakterystyczne czerwono-białe plastikowe torby z Targetu często gromadzą się w amerykańskich domach i są symbolem impulsywnych, niepotrzebnych zakupów.",
                "wordplay": "Humor opiera się na kontraście: związek układa się dobrze, ale jedynym sekretem partnera jest komiczne 'chomikowanie' (hoarding) zwykłych toreb na zakupy, co jest drobnym, nieszkodliwym dziwactwem w porównaniu do prawdziwych problemów w związkach.",
                "sarcasm": "Ton jest lekki, anegdotyczny i lekko wyolbrzymiony. Taylor Tomlinson używa autoironii, opisując codzienne życie.",
                "explanation": "Taylor Tomlinson żartuje z powszechnego nawyku gromadzenia plastikowych reklamówek ze znanego sklepu. Słowo 'hoarder' (zbieracz/chomik) zazwyczaj kojarzy się z chorobliwym zbieractwem, ale tutaj odnosi się do niewinnego, codziennego zwyczaju jej chłopaka."
            }, ensure_ascii=False)
        elif "golf" in user_prompt_lower or "crooked" in user_prompt_lower or "stick" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "Oto gra, w której uderzasz piłkę do kieszeni stołu bilardowego, ale ta kieszeń jest oddalona o 400 jardów i robisz to za pomocą zakrzywionego kija!",
                "cultural_context": "Robin Williams parodiuje szkockie pochodzenie golfa. Przedstawia go z perspektywy rzekomego pijanego Szkota wymyślającego najbardziej absurdalne zasady sportowe na świecie.",
                "wordplay": "Williams nazywa dołek golfowy 'kieszenią stołu bilardowego' (pool table pocket), a kij golfowy 'zakrzywionym patykiem' (crooked stick), aby ośmieszyć elegancję i powagę przypisywaną dziś golfowi.",
                "sarcasm": "Maksymalna ekspresja, wysoka energia, gwałtowne przejścia tonalne i charakterystyczny szkocki akcent.",
                "explanation": "Klip w komiczny sposób odziera golf z aury elitarności i sportowej powagi, ukazując jego podstawowe mechaniki jako skrajnie nielogiczne i frustrujące."
            }, ensure_ascii=False)
        elif "america" in user_prompt_lower or "good" in user_prompt_lower or "bragging" in user_prompt_lower or "south africa" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "W Ameryce ludzie mówią 'I'm good' w znaczeniu 'Nie, dziękuję'. W Afryce Południowej, jeśli powiesz 'I'm good', myślą, że chwalisz się swoim życiem!",
                "cultural_context": "Trevor Noah, pochodzący z RPA, porównuje amerykańskie konwencje językowe z południowoafrykańskimi. Wskazuje na kulturowe różnice w interpretacji z pozoru prostych zwrotów.",
                "wordplay": "Gra słów opiera się na wieloznaczności zwrotu 'I'm good'. W USA to grzecznościowa odmowa, a dosłownie w innych krajach anglojęzycznych może brzmieć jak przechwałka: 'U mnie wszystko świetnie'.",
                "sarcasm": "Żartobliwy ton, imitacja zdziwienia amerykańskim stylem bycia.",
                "explanation": "Trevor Noah pokazuje, jak te same angielskie słowa mogą prowadzić do nieporozumień w zależności od kraju i kultury."
            }, ensure_ascii=False)
        elif "solomon" in user_prompt_lower or "gold" in user_prompt_lower or "spam" in user_prompt_lower or "james" in user_prompt_lower or "reply" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "Kilka lat temu otrzymałem e-mail od faceta o imieniu Solomon. I napisał: 'Mam dla Ciebie interesującą propozycję dotyczącą złota'.",
                "cultural_context": "Żart odnosi się do powszechnych w internecie tzw. 'nigeryjskich przekrętów' (419 scams), w których oszuści obiecują ogromne bogactwa (np. złoto lub spadki) w zamian za drobne opłaty. Zamiast zignorować spam, James Veitch postanawia podjąć grę.",
                "wordplay": "Humor opiera się na tym, jak dosłownie i poważnie komik traktuje oczywiste oszustwo internetowe, co doprowadza oszusta do frustracji.",
                "sarcasm": "Lekki, anegdotyczny ton z elementami absurdu i wesołej naiwności.",
                "explanation": "James Veitch w komiczny sposób opisuje swoją korespondencję ze spamerem, zamieniając irytujący element codziennego życia w zabawną, absurdalną historię."
            }, ensure_ascii=False)
        elif "argument" in user_prompt_lower or "room" in user_prompt_lower or "monty" in user_prompt_lower or "python" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "Czy to jest właściwy pokój na kłótnię? Powiedziałem ci już raz. Nie, nie powiedziałeś! Tak, powiedziałem.",
                "cultural_context": "Klinika Kłótni (Argument Clinic) to słynny skecz Monty Pythona z 1972 roku. Przedstawia absurdalny świat, w którym ludzie płacą za profesjonalne kłótnie, obelgi czy narzekanie.",
                "wordplay": "Skecz satyrycznie ukazuje definicję kłótni. Rozmówca twierdzi, że kłótnia to nie jest zwykłe zaprzeczanie ('Argument is a connected series of statements to establish a definite proposition. It isn't just saying no it isn't!').",
                "sarcasm": "Klasyczna brytyjska ironia, formalny i poważny ton zestawiony z kompletnie absurdalną sytuacją.",
                "explanation": "Monty Python wyśmiewa ludzką skłonność do sporów oraz biurokrację, pokazując kłótnię jako komercyjną usługę."
            }, ensure_ascii=False)
        elif "teenager" in user_prompt_lower or "grunt" in user_prompt_lower or "jeff" in user_prompt_lower or "allen" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "Mam dwóch synów, są teraz nastolatkami. Jeśli masz nastolatków, wiesz o czym mówię. Oni nie mówią, tylko chrząkają.",
                "cultural_context": "Jeff Allen odnosi się do uniwersalnego archetypu milczącego i zbuntowanego nastolatka, który komunikuje się z rodzicami wyłącznie monosylabami i chrząknięciami (grunts).",
                "wordplay": "Komik używa dźwiękonaśladowczego słowa 'grunt' (chrząknięcie/mruknięcie), aby opisać cały zasób słownictwa dorastającego chłopca.",
                "sarcasm": "Ton zmęczonego, acz kochającego rodzica, posługującego się humorem obserwacyjnym i życiową mądrością.",
                "explanation": "Żart wywołuje natychmiastowe porozumienie z widzami będącymi rodzicami, którzy rozpoznają to zachowanie u własnych dzieci."
            }, ensure_ascii=False)
        elif "unsubscribe" in user_prompt_lower or "duck" in user_prompt_lower or "agony" in user_prompt_lower:
            return json.dumps({
                "literal_meaning": "To jest agonia próby wypisania się z subskrypcji. Otrzymałem e-mail z supermarketu...",
                "cultural_context": "Żart opowiada o frustrującej i niemal niemożliwej procedurze wypisania się z listy mailingowej (unsubscribe). James Veitch przekształca nudny proces biurokratyczny w absurdalną grę z działem obsługi klienta.",
                "wordplay": "Humor opiera się na wyolbrzymianiu małych problemów dnia codziennego (spam marketingowy) do rangi wielkiej egzystencjalnej bitwy.",
                "sarcasm": "Sarkastyczny, zirytowany, ale jednocześnie bardzo wesoły ton.",
                "explanation": "Komik opisuje, jak frustracja związana ze spamem handlowym przerodziła się w tygodniową korespondencję na temat gumowej kaczki, obnażając bezduszność automatycznych systemów obsługi klienta."
            }, ensure_ascii=False)
        else:
            return json.dumps({
                "literal_meaning": "Dosłowne znaczenie analizowanego fragmentu stand-upu.",
                "cultural_context": "Kontekst kulturowy i odniesienia specyficzne dla krajów anglojęzycznych (np. popularne marki, zwyczaje lub postacie).",
                "wordplay": "Gra słów, dwuznaczność lub humorystyczne skojarzenia użyte w tym fragmencie.",
                "sarcasm": "Ocena stopnia sarkazmu, ironii i sposobu wypowiedzi komika.",
                "explanation": "Pełne objaśnienie dlaczego ta linijka jest zabawna i co mówi nam o języku oraz kulturze."
            }, ensure_ascii=False)

    # 0a. Generate Summary Report Mock
    if "activity_log" in user_prompt_lower or "student's learning session" in system_prompt.lower() or "generate-summary" in user_prompt_lower:
        return json.dumps({
            "listening_analysis": {
                "completed_entire_text": True,
                "sentences_listened": 12,
                "total_sentences": 12,
                "feedback_pl": "Świetna robota! Odsłuchałeś całe opowiadanie, dbając o przyswojenie pełnego kontekstu tekstu."
            },
            "engagement_analysis": {
                "level": "Wysokie",
                "dictionary_checks_count": 5,
                "saved_words_count": 2,
                "feedback_pl": "Bardzo wysoka aktywność. Sprawdzałeś definicje w podręcznym słowniku i dodawałeś nowe wyrażenia, co stymuluje pamięć długotrwałą."
            },
            "pronunciation_drills": [
                {
                    "word": "Curse of Knowledge",
                    "translation": "Przekleństwo wiedzy",
                    "example": "To communicate effectively, leaders must overcome the curse of knowledge.",
                    "times_listened": 3,
                    "was_mispronounced": true
                }
            ],
            "vocabulary_analysis": {
                "added_words": ["fluency", "biography"],
                "forgotten_words": [
                    {
                        "word": "curiosity",
                        "translation": "ciekawość",
                        "example": "Curiosity is the fuel for effective language acquisition.",
                        "reason_pl": "To słowo było sprawdzane lub odsłuchiwane w tej sesji kilkukrotnie, lecz nie zapisałeś go do notesu."
                    }
                ]
            }
        }, ensure_ascii=False)

    # 0. Explain Word / Phrase
    if "detailed dictionary entry" in user_prompt_lower or "explain-word" in user_prompt_lower:
        match = re.search(r"English word or phrase '([^']+)'", user_prompt, re.IGNORECASE)
        word = match.group(1) if match else "word"
        
        # Determine if it is a phrase
        is_phrase = len(word.split()) > 1
        
        if is_phrase:
            meanings = [
                {
                    "partOfSpeech": "phrase",
                    "definition_en": f"A common English phrase meaning: {word}.",
                    "definition_pl": f"Popularne angielskie wyrażenie oznaczające: {word} (tłumaczenie).",
                    "examples": [
                        {
                            "en": f"You should try to use '{word}' in a sentence.",
                            "pl": f"Powinieneś spróbować użyć '{word}' w zdaniu."
                        }
                    ]
                }
            ]
            phonetic = "N/A"
        else:
            meanings = [
                {
                    "partOfSpeech": "noun",
                    "definition_en": f"A single meaningful element of speech: {word}.",
                    "definition_pl": f"Odrębny i znaczący element mowy: {word}.",
                    "examples": [
                        {
                            "en": f"This is an example of the word '{word}'.",
                            "pl": f"To jest przykład słowa '{word}'."
                        }
                    ]
                },
                {
                    "partOfSpeech": "verb",
                    "definition_en": f"To perform an action related to: {word}.",
                    "definition_pl": f"Wykonywać czynność związaną z: {word}.",
                    "examples": [
                        {
                            "en": f"Can you '{word}' this for me?",
                            "pl": f"Czy możesz to '{word}' dla mnie?"
                        }
                    ]
                }
            ]
            phonetic = f"/{word} IPA/"
            
        return json.dumps({
            "word": word,
            "phonetic": phonetic,
            "direct_translations": [f"{word} (tłumaczenie)"],
            "meanings": meanings
        }, ensure_ascii=False)

    # 1. Translate
    elif "translate the english word" in user_prompt_lower:
        match = re.search(r"Translate the English word or phrase '([^']+)'", user_prompt, re.IGNORECASE)
        word = match.group(1) if match else "hello"
        translation = MOCK_TRANSLATIONS.get(word.lower().strip(), f"{word} (tłumaczenie)")
        return translation
        
    # 2. Grammar Analysis
    elif "wyszukaj trzy różne" in user_prompt_lower or "analyze-grammar" in user_prompt_lower:
        analysis = [
            {
                "title": "Past Simple",
                "example_sentence": "She walked to the school yesterday.",
                "explanation": "Czas Past Simple służy do opisywania zakończonych czynności w przeszłości."
            },
            {
                "title": "Present Continuous",
                "example_sentence": "He is learning English right now.",
                "explanation": "Czas Present Continuous wyraża czynności odbywające się w tym momencie."
            },
            {
                "title": "Modal Verbs",
                "example_sentence": "You must practice every day.",
                "explanation": "Czasownik modalny 'must' oznacza konieczność lub obowiązek."
            }
        ]
        return json.dumps(analysis, ensure_ascii=False)
        
    # 3. Mastery Prepare
    elif "split the following english text into logical" in user_prompt_lower or "mastery_prompt" in user_prompt_lower or "mastery-prepare" in user_prompt_lower:
        match = re.search(r'Text to analyze:\s*"(.*?)"', user_prompt, re.DOTALL)
        text = match.group(1) if match else "Welcome to AI English Buddy. Let's learn English together."
        
        sentences = [s.strip() for s in text.split('.') if s.strip()]
        results = []
        for s in sentences:
            words = s.split()
            segments = []
            for i in range(0, len(words), 4):
                segments.append(" ".join(words[i:i+4]))
            
            translation = s
            s_lower = s.lower()
            if "welcome" in s_lower:
                translation = "Witaj w AI English Buddy."
            elif "learn" in s_lower:
                translation = "Uczmy się angielskiego razem."
            else:
                translation = f"{s} (Tłumaczenie)"
                
            results.append({
                "en": s + ".",
                "pl": translation,
                "segments": segments
            })
        return json.dumps(results, ensure_ascii=False)
        
    # 4. Mastery Evaluate
    elif "evaluate the student's pronunciation" in user_prompt_lower or "evaluation_prompt" in user_prompt_lower:
        target_match = re.search(r'Target:\s*"(.*?)"', user_prompt)
        trans_match = re.search(r'Transcription:\s*"(.*?)"', user_prompt)
        original_text = target_match.group(1) if target_match else ""
        transcription = trans_match.group(1) if trans_match else ""
        
        target_words = re.findall(r'\b[a-zA-Z]{3,}\b', original_text.lower())
        trans_words = set(re.findall(r'\b[a-zA-Z]{3,}\b', transcription.lower()))
        mispronounced = [w for w in target_words if w not in trans_words]
        
        if target_words:
            intersection = set(target_words).intersection(trans_words)
            score = int((len(intersection) / len(set(target_words))) * 100)
        else:
            score = 100
        score = max(50, min(100, score))
        
        corrections = "Brak błędów" if score > 85 else f"Zwróć uwagę na wymowę słów: {', '.join(mispronounced)}."
        tip = "Bardzo ładne tempo i intonacja." if score > 85 else "Spróbuj mówić wyraźniej i głośniej."
        
        return json.dumps({
            "score": score,
            "transcription": transcription,
            "corrections": corrections,
            "tip": tip,
            "mispronounced_words": mispronounced
        }, ensure_ascii=False)
        
    # 5. Generate Questions
    elif "comprehension questions in english" in user_prompt_lower:
        return json.dumps([
            {"question": "What is the main topic of the story?"},
            {"question": "Who is the protagonist of the story?"},
            {"question": "What did they learn at the end?"}
        ], ensure_ascii=False)
        
    # 6. Evaluate Answer
    elif "comprehension question about a story" in user_prompt_lower:
        return json.dumps({
            "is_correct": True,
            "score": 90,
            "feedback": "Twoja odpowiedź jest poprawna i odnosi się do pytania."
        }, ensure_ascii=False)
        
    # 7. Chat Next
    elif "holding a voice-based conversation" in system_prompt.lower() or "voice-based conversation" in user_prompt_lower:
        trans_match = re.search(r'Latest Student\'s Answer:\s*"(.*?)"', user_prompt)
        transcription = trans_match.group(1) if trans_match else ""
        return json.dumps({
            "user_evaluation": {
                "score": 95,
                "is_correct": True,
                "feedback": "Great job answering that question."
            } if transcription else None,
            "bot_response": "What did the main character do next in the story?"
        }, ensure_ascii=False)
        
    # 8a. Generate Story Continuation
    elif "write the next part" in user_prompt_lower or "story so far" in user_prompt_lower:
        part_match = re.search(r"write the next part \(part (\d+)\)", user_prompt_lower)
        part_num = part_match.group(1) if part_match else "2"
        
        protagonist = "Alex"
        prot_match = re.search(r"protagonist name: The main character MUST be named '([^']+)'", user_prompt, re.IGNORECASE)
        if prot_match:
            protagonist = prot_match.group(1)
            
        topics = []
        for t in PREDEFINED_TOPICS:
            if t.lower() in user_prompt_lower:
                topics.append(t)
                
        title = f"Chapter {part_num}: The Adventure Continues"
        story = f"In Part {part_num} of the story, {protagonist} continued the journey. " \
                f"Armed with new insights about {', '.join(topics) if topics else 'English'}, {protagonist} faced new challenges. " \
                f"Every challenge was a learning opportunity that highlighted interesting grammar and phrasal verbs. " \
                f"This is a mocked continuation of the story, generated locally for Part {part_num}."
                
        return json.dumps({
            "title": title,
            "story": story
        }, ensure_ascii=False)
        
    # 8b. Popular Science / Cognitive Bias Mock
    elif "popular science" in user_prompt_lower or "cognitive bias" in user_prompt_lower:
        title = "The Curse of Knowledge: The Paradox of Expertise"
        story = (
            "Yesterday, we discussed the Ostrich Effect and how pulling your head out of the sand "
            "allows you to transform uncomfortable feedback into a powerful roadmap for your fluency. "
            "Today, we turn our attention to a communication barrier that arises not from a lack of "
            "information, but from an abundance of it: The Curse of Knowledge. This cognitive bias "
            "occurs when an individual, having thoroughly mastered a specific topic, finds it genuinely "
            "impossible to judge a situation from the perspective of a less-informed person. Once you "
            "acquire a piece of information or develop a complex skill, your brain automatically alters "
            "its default settings, mistakenly assuming that what is obvious to you must be equally "
            "transparent and intuitive to everyone else.\n\n"
            "In the realm of language acquisition, the Curse of Knowledge creates a frustrating divide "
            "when advanced learners try to explain professional or technical concepts in English. When "
            "you reach a high level of vocabulary within your specific industry, you might completely "
            "forget how dense, abstract, and confusing that terminology sounds to a colleague from a "
            "different department or a client who is a non-native beginner. You assume they grasp the "
            "underlying context simply because it feels like second nature to you. To overcome this "
            "curse and achieve true executive presence, you must deliberately practice the art of "
            "translation and simplification. True fluency is not just about commanding a vast library "
            "of complex jargon; it is about having the agility to adjust your linguistic framework so "
            "that your message lands with absolute clarity, regardless of your listener's background."
        )
        return json.dumps({
            "title": title,
            "story": story
        }, ensure_ascii=False)
        
    # 8. Generate Story (default)
    else:
        if "bilingual reading lesson" in user_prompt_lower or "section 1" in system_prompt.lower() or "mindfulness" in user_prompt_lower:
            title = "Mindfulness in the Workplace: Focus and Well-being"
            story = (
                "Section 1\n"
                "Mindfulness is more than just a buzzword; it is a powerful tool that can significantly enhance productivity and well-being in the workplace. By adopting mindfulness practices, individuals can improve their focus, reduce stress, and foster a more collaborative environment. Mindfulness encourages employees to stay present in their tasks, which helps to minimize distractions and increases overall efficiency. As workplaces become more demanding and fast-paced, the integration of mindfulness can serve as a necessary counterbalance to the chaos of modern job demands.\n\n"
                "In addition to personal benefits, cultivating a culture of mindfulness can positively impact team dynamics and organizational health. When employees practice mindfulness, they develop greater emotional intelligence and empathy, leading to improved communication and stronger relationships among colleagues. This heightened awareness not only enhances individual performance but also paves the way for a more cohesive and innovative team. Therefore, incorporating mindfulness into workplace routines is an essential strategy for fostering a thriving and resilient workforce.\n\n"
                "Polish Translation\n"
                "Mindfulness to coś więcej niż modne hasło; to potężne narzędzie, które może znacznie poprawić produktywność i dobrostan w miejscu pracy. Przyjmując praktyki uważności, osoby mogą poprawić swoją koncentrację, zredukować stres i sprzyjać bardziej współpracującemu środowisku. Uważność zachęca pracowników do pozostawania obecnymi w swoich zadaniach, co pomaga zminimalizować rozproszenia i zwiększa ogólną wydajność. W miarę jak miejsca pracy stają się coraz bardziej wymagające i szybkie, integracja mindfulness może być koniecznym przeciwwagą dla chaosu nowoczesnych wymagań zawodowych.\n\n"
                "Oprócz korzyści indywidualnych, kultywowanie kultury uważności może pozytywnie wpływać na dynamikę zespołu i zdrowie organizacyjne. Kiedy pracownicy praktykują mindfulness, rozwijają większą inteligencję emocjonalną i empatię, co prowadzi do lepszej komunikacji i silniejszych relacji wśród kolegów. Ta podwyższona świadomość nie tylko poprawia indywidualną wydajność, ale także toruje drogę do bardziej spójnego i innowacyjnego zespołu. Dlatego włączenie mindfulness do codziennych rutyn w miejscu pracy jest kluczową strategią wspierania kwitnącej i odpornej siły roboczej.\n\n"
                "Section 2\n"
                "Paragraph 1\n"
                "Mindfulness to coś więcej niż modne hasło (Mindfulness is more than just a buzzword); to potężne narzędzie (it is a powerful tool), które może znacznie poprawić produktywność i dobrostan w miejscu pracy (that can significantly enhance productivity and well-being in the workplace). Przyjmując praktyki uważności (By adopting mindfulness practices), osoby mogą poprawić swoją koncentrację (individuals can improve their focus), zredukować stres (reduce stress), i sprzyjać bardziej współpracującemu środowisku (and foster a more collaborative environment). Uważność zachęca pracowników do pozostawania obecnymi w swoich zadaniach (Mindfulness encourages employees to stay present in their tasks), co pomaga zminimalizować rozproszenia i zwiększa ogólną wydajność (which helps to minimize distractions and increases overall efficiency). W miarę jak miejsca pracy stają się coraz bardziej wymagające i szybkie (As workplaces become more demanding and fast-paced), integracja mindfulness może być koniecznym przeciwwagą (the integration of mindfulness can serve as a necessary counterbalance) dla chaosu nowoczesnych wymagań zawodowych (to the chaos of modern job demands).\n\n"
                "Paragraph 2\n"
                "Oprócz korzyści indywidualnych (In addition to personal benefits), kultywowanie kultury uważności (cultivating a culture of mindfulness) może pozytywnie wpływać na dynamikę zespołu i zdrowie organizacyjne (can positively impact team dynamics and organizational health). Kiedy pracownicy praktykują mindfulness (When employees practice mindfulness), rozwijają większą inteligencję emocjonalną i empatię (they develop greater emotional intelligence and empathy), co prowadzi do lepszej komunikacji i silniejszych relacji wśród kolegów (leading to improved communication and stronger relationships among colleagues). Ta podwyższona świadomość (This heightened awareness) nie tylko poprawia indywidualną wydajność (not only enhances individual performance), ale także toruje drogę do bardziej spójnego i innowacyjnego zespołu (but also paves the way for a more cohesive and innovative team). Dlatego włączenie mindfulness do codziennych rutyn w miejscu pracy (Therefore, incorporating mindfulness into workplace routines) jest kluczową strategią (is an essential strategy) wspierania kwitnącej i odpornej siły roboczej (for fostering a thriving and resilient workforce)."
            )
            return json.dumps({
                "title": title,
                "story": story
            }, ensure_ascii=False)

        topics = []
        for t in PREDEFINED_TOPICS:
            if t.lower() in user_prompt_lower:
                topics.append(t)
        
        protagonist = "Alex"
        prot_match = re.search(r"protagonist name: The main character MUST be named '([^']+)'", user_prompt, re.IGNORECASE)
        if prot_match:
            protagonist = prot_match.group(1)
            
        title = f"The Journey of {protagonist}"
        if topics:
            title += f" through {', '.join(topics)}"
            
        story = f"Once upon a time, {protagonist} was thinking about the wonders of {', '.join(topics) if topics else 'the world'}. " \
                f"With a curious mind, {protagonist} embarked on a lifetime adventure. " \
                f"Every step brought new lessons, phrasal verbs to use, and idioms to learn. " \
                f"At the end of the day, {protagonist} realized that learning English was the key to unlocking these mysteries. " \
                f"This is a mocked educational story generated locally because no API keys were configured in your .env file."
                
        return json.dumps({
            "title": title,
            "story": story
        }, ensure_ascii=False)

class MockChatCompletionMessage:
    def __init__(self, content):
        self.content = content

class MockChatCompletionChoice:
    def __init__(self, content):
        self.message = MockChatCompletionMessage(content)

class MockChatCompletionResponse:
    def __init__(self, content):
        self.choices = [MockChatCompletionChoice(content)]

class MockCompletions:
    def create(self, model, messages, response_format=None):
        user_prompt = messages[-1]["content"] if messages else ""
        system_prompt = messages[0]["content"] if len(messages) > 1 and messages[0]["role"] == "system" else ""
        mock_content = generate_mock_ai_content(user_prompt, system_prompt)
        return MockChatCompletionResponse(mock_content)

class MockChat:
    def __init__(self):
        self.completions = MockCompletions()

class MockOpenAIClient:
    def __init__(self):
        self.chat = MockChat()

# Klient Gemini (Wyłączny silnik AI w projekcie Speakling)
client = None
gemini_client = None
openai_client = None
deepseek_client = None
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

if GEMINI_API_KEY:
    try:
        gemini_client = OpenAI(
            api_key=GEMINI_API_KEY,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        print("Klient Gemini zainicjalizowany jako wyłączny silnik AI.")
    except Exception as e_gem:
        print(f"Błąd inicjalizacji klienta Gemini: {e_gem}")

preferred_provider = "gemini"

if gemini_client:
    client = gemini_client
    MODEL_NAME = "gemini-flash-lite-latest"
    API_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    API_TOKEN = GEMINI_API_KEY
    print("Główny klient AI: Google Gemini (gemini-flash-lite-latest).")
else:
    print("OSTRZEŻENIE: Brak GEMINI_API_KEY. Używam lokalnego mocka AI.")
    MODEL_NAME = "gemini-mock"
    API_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    API_TOKEN = ""
    client = MockOpenAIClient()

import secrets

USAGE_LOG_EXECUTOR = ThreadPoolExecutor(max_workers=4)
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS = {}
_DAILY_QUOTA_BUCKETS = {}

def get_client_ip():
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return (request.remote_addr or "unknown").strip()

def check_rate_limit(bucket_key, max_calls, window_seconds):
    """Thread-safe sliding window rate limiter returning (allowed, retry_after_seconds)."""
    now = time.time()
    with _RATE_LIMIT_LOCK:
        if len(_RATE_LIMIT_BUCKETS) > 10000:
            cutoff_global = now - 3600
            stale = [k for k, ts in _RATE_LIMIT_BUCKETS.items() if not ts or ts[-1] < cutoff_global]
            for k in stale[:5000]:
                _RATE_LIMIT_BUCKETS.pop(k, None)
        timestamps = _RATE_LIMIT_BUCKETS.get(bucket_key, [])
        cutoff = now - window_seconds
        timestamps = [t for t in timestamps if t > cutoff]
        if len(timestamps) >= max_calls:
            retry_after = max(1, int(timestamps[0] + window_seconds - now) + 1)
            _RATE_LIMIT_BUCKETS[bucket_key] = timestamps
            return False, retry_after
        timestamps.append(now)
        _RATE_LIMIT_BUCKETS[bucket_key] = timestamps
        return True, 0

_AI_GUARD_CACHE = None

def get_ai_guard_config(force_refresh=False):
    global _AI_GUARD_CACHE
    now = time.time()
    if not force_refresh and _AI_GUARD_CACHE and _AI_GUARD_CACHE[0] > now:
        return dict(_AI_GUARD_CACHE[1])
    cfg = {"ai_enabled": True, "global_daily_limit": 1500}
    try:
        if 'db' in globals() and db is not None:
            snap = db.collection('system_config').document('ai_guard').get()
            if snap.exists:
                d = snap.to_dict() or {}
                cfg["ai_enabled"] = d.get("ai_enabled", True) is not False
                gcap = d.get("global_daily_limit")
                if isinstance(gcap, (int, float)) and gcap >= 0:
                    cfg["global_daily_limit"] = int(gcap)
    except Exception as e:
        print(f"[AI_GUARD] Błąd odczytu konfiguracji: {e}")
    _AI_GUARD_CACHE = (now + 30.0, cfg)
    return dict(cfg)


@app.route("/api/admin/ai-guard", methods=['GET', 'PUT'])
def admin_ai_guard():
    global _AI_GUARD_CACHE
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403
    if request.method == 'PUT':
        body = request.get_json(silent=True) or {}
        updates = {"updated_at": datetime.utcnow().isoformat(), "updated_by": user_email}
        if isinstance(body.get("ai_enabled"), bool):
            updates["ai_enabled"] = body["ai_enabled"]
        if isinstance(body.get("global_daily_limit"), (int, float)) and body["global_daily_limit"] >= 0:
            updates["global_daily_limit"] = int(body["global_daily_limit"])
        if 'db' in globals() and db is not None:
            db.collection('system_config').document('ai_guard').set(updates, merge=True)
        _AI_GUARD_CACHE = None
    cfg = get_ai_guard_config(force_refresh=True)
    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    global_used = _DAILY_QUOTA_BUCKETS.get(f"{today_str}:__global__:all", 0)
    return jsonify({"config": cfg, "today": today_str, "today_global_calls": global_used}), 200


def enforce_user_ai_quota(user_email, category="llm"):
    """Enforces global Kill Switch, burst & daily rate limits per authenticated user to stop runaway loops or cost abuse."""
    if not user_email:
        return False, (jsonify({"error": "Wymagane zalogowanie"}), 401)

    if is_admin(user_email):
        allowed, retry = check_rate_limit(f"admin:{user_email}:{category}", 180, 60)
        if not allowed:
            return False, (jsonify({"error": f"Przekroczono limit bezpieczeństwa zapytań ({retry}s)."}), 429)
        return True, None

    guard_cfg = get_ai_guard_config()
    if not guard_cfg.get("ai_enabled", True):
        return False, (jsonify({"error": "Funkcje AI są chwilowo wstrzymane przez administratora. Spróbuj później."}), 503)

    sub = get_user_subscription(user_email)
    tier = sub.get("tier", "starter")
    is_paid = tier in ("pro", "intensive") and sub.get("status") in ("active", "trialing")

    burst_limits = {
        "llm": (35 if is_paid else 20, 60),
        "tts": (60 if is_paid else 30, 60),
        "stt": (35 if is_paid else 20, 60),
        "email": (5 if is_paid else 3, 3600),
        "live_token": (15 if is_paid else 6, 3600),
        "gcp_tts": (20 if is_paid else 10, 3600),
    }
    daily_caps = {
        "llm": 600 if is_paid else 80,
        "tts": 1200 if is_paid else 150,
        "stt": 600 if is_paid else 80,
        "email": 25 if is_paid else 5,
        "live_token": 40 if is_paid else 12,
        "gcp_tts": 60 if is_paid else 15,
    }

    burst_max, burst_win = burst_limits.get(category, (30, 60))
    ok_burst, retry = check_rate_limit(f"burst:{user_email}:{category}", burst_max, burst_win)
    if not ok_burst:
        return False, (jsonify({"error": f"Zbyt wiele zapytań. Spróbuj ponownie za {retry} s."}), 429)

    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    daily_key = f"{today_str}:{user_email}:{category}"
    global_key = f"{today_str}:__global__:all"
    daily_limit = daily_caps.get(category, 200)
    global_limit = int(guard_cfg.get("global_daily_limit", 1500))
    with _RATE_LIMIT_LOCK:
        if len(_DAILY_QUOTA_BUCKETS) > 10000:
            stale_days = [k for k in _DAILY_QUOTA_BUCKETS if not k.startswith(today_str)]
            for k in stale_days:
                _DAILY_QUOTA_BUCKETS.pop(k, None)
        used_global = _DAILY_QUOTA_BUCKETS.get(global_key, 0)
        if global_limit > 0 and used_global >= global_limit:
            return False, (jsonify({"error": "Osiągnięto dzienny limit bezpieczeństwa AI platformy. Spróbuj ponownie jutro."}), 429)
        used_today = _DAILY_QUOTA_BUCKETS.get(daily_key, 0)
        if used_today >= daily_limit:
            return False, (jsonify({"error": "Osiągnięto dzienny limit bezpieczeństwa dla tej funkcji. Spróbuj ponownie jutro lub przejdź na wyższy pakiet."}), 429)
        _DAILY_QUOTA_BUCKETS[daily_key] = used_today + 1
        _DAILY_QUOTA_BUCKETS[global_key] = used_global + 1

    return True, None

def _get_grant_signing_secret():
    raw = os.getenv("ADMIN_GRANT_SECRET") or os.getenv("EMAIL_PASSWORD") or os.getenv("GEMINI_API_KEY") or "speakling_internal_hmac_secret"
    return hashlib.sha256(str(raw).encode("utf-8")).digest()

def _sign_mode_grant_token(email, mode):
    msg = f"{email.strip().lower()}:{mode.strip()}".encode("utf-8")
    return hmac.new(_get_grant_signing_secret(), msg, hashlib.sha256).hexdigest()

def _verify_mode_grant_token(email, mode, provided_token):
    if not provided_token or not email or not mode:
        return False
    expected = _sign_mode_grant_token(email, mode)
    return hmac.compare_digest(str(provided_token).strip(), expected)

def log_api_usage(user_email, service, feature, model, prompt_tokens=0, completion_tokens=0, quantity=0, **kwargs):
    if not user_email or user_email == "guest@speakling.ai":
        return
    try:
        from datetime import datetime
        cost_usd = 0.0
        service_normalized = str(service).lower()
        model_str = str(model).lower()

        if service_normalized in ['google_gemini', 'gemini', 'vertex_ai']:
            # Cennik Google Gemini Multimodal Live API oraz modeli Flash:
            # Wejście audio: $3.00 / 1M tokenów audio ($0.000003/tok)
            # Wyjście audio: $12.00 / 1M tokenów audio ($0.000012/tok)
            # Wejście tekst: $0.075 / 1M tokenów ($0.000000075/tok)
            # Wyjście tekst: $0.30 / 1M tokenów ($0.0000003/tok)
            if feature == 'live_session_token':
                cost_usd = 0.0
            elif 'audio' in model_str or 'native' in model_str or 'live' in model_str:
                if prompt_tokens > 0 or completion_tokens > 0:
                    cost_usd = (prompt_tokens * 0.000003) + (completion_tokens * 0.000012)
                elif quantity > 0:
                    # Estymacja na podstawie czasu trwania rozmowy w sekundach (~$0.027 / min)
                    cost_usd = quantity * 0.00045
            else:
                cost_usd = (prompt_tokens * 0.000000075) + (completion_tokens * 0.0000003)
        else:
            cost_usd = (prompt_tokens * 0.000000075) + (completion_tokens * 0.0000003)

        cost_pln = cost_usd * 4.0

        usage_data = {
            'user_email': user_email,
            'timestamp': firestore.SERVER_TIMESTAMP if ('firestore' in globals() and firestore) else datetime.utcnow(),
            'service': service,
            'feature': feature,
            'model': model,
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'total_tokens': prompt_tokens + completion_tokens,
            'quantity': quantity,
            'cost_usd': cost_usd,
            'cost_pln': cost_pln
        }

        def _persist_usage():
            try:
                if 'db' in globals() and db is not None:
                    if hasattr(db, 'collection'):
                        db.collection('api_usage').add(usage_data)
                    else:
                        import uuid
                        mock_db.write_doc('api_usage', str(uuid.uuid4()), usage_data)
                else:
                    if 'mock_db' in globals() and mock_db is not None:
                        import uuid
                        mock_db.write_doc('api_usage', str(uuid.uuid4()), usage_data)
            except Exception as e_inner:
                print(f"Error logging API usage (async): {e_inner}", flush=True)

        USAGE_LOG_EXECUTOR.submit(_persist_usage)
    except Exception as e:
        print(f"Error logging API usage: {e}", flush=True)


EXHAUSTED_PROVIDERS = {}

DEFAULT_CHEAP_GEMINI_MODELS = [
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-3.5-flash",
]
DEFAULT_ADVANCED_GEMINI_MODELS = [
    "gemini-3.5-flash",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
]


def _dedupe_models(models):
    seen = set()
    ordered = []
    for m in models:
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)
    return ordered


def _is_transient_ai_error(err_str):
    lower = (err_str or "").lower()
    return any(k in lower for k in (
        "503", "unavailable", "high demand", "overloaded", "try again later",
        "429", "resource_exhausted", "rate limit", "too many requests",
        "500", "502", "504", "timeout", "timed out", "connection reset",
    ))


def _is_model_not_found_error(err_str):
    lower = (err_str or "").lower()
    return any(k in lower for k in ("404", "not found", "does not exist", "is not supported for"))


def get_candidate_providers(custom_client=None, custom_model=None, model_tier="cheap"):
    tier_defaults = DEFAULT_ADVANCED_GEMINI_MODELS if model_tier == "advanced" else DEFAULT_CHEAP_GEMINI_MODELS
    model_chain = _dedupe_models([custom_model] + tier_defaults) if custom_model else list(tier_defaults)

    if custom_client:
        if custom_model:
            return [("custom", custom_client, custom_model)]
        return [("custom", custom_client, m) for m in model_chain]

    active_cli = gemini_client or (client if client and not isinstance(client, MockOpenAIClient) else None)
    if not active_cli:
        return []

    return [("gemini", active_cli, m) for m in model_chain]


def track_chat_completion(user_email, feature, messages, response_format=None, custom_client=None, custom_model=None, model_tier="cheap", **kwargs):
    candidates = get_candidate_providers(custom_client, custom_model, model_tier)
    if not candidates and client and not isinstance(client, MockOpenAIClient):
        tier_defaults = DEFAULT_ADVANCED_GEMINI_MODELS if model_tier == "advanced" else DEFAULT_CHEAP_GEMINI_MODELS
        model_chain = _dedupe_models([custom_model] + tier_defaults) if custom_model else list(tier_defaults)
        candidates = [('gemini', client, m) for m in model_chain]

    if not candidates:
        raise Exception("Brak skonfigurowanych dostawców AI.")

    last_error = None
    # Maksymalnie 3 modele i bez wielokrotnego mnożenia wywołań (ochrona przed pętlami retry)
    retryable_candidates = list(candidates)[:3]
    transient_candidates = []

    for service, cli, model in retryable_candidates:
        try:
            req_kwargs = {
                "model": model,
                "messages": messages,
                **kwargs
            }
            if "gemini" in model.lower() and "max_tokens" in req_kwargs:
                del req_kwargs["max_tokens"]

            if response_format:
                req_kwargs["response_format"] = response_format

            ai_response = cli.chat.completions.create(**req_kwargs)

            try:
                usage = getattr(ai_response, 'usage', None)
                if usage:
                    log_api_usage(
                        user_email=user_email or "guest@speakling.ai",
                        service=service,
                        feature=feature,
                        model=model,
                        prompt_tokens=getattr(usage, 'prompt_tokens', 0) or 0,
                        completion_tokens=getattr(usage, 'completion_tokens', 0) or 0
                    )
            except Exception as e_log:
                print(f"Error logging chat completion: {e_log}", flush=True)

            return ai_response
        except Exception as e_prov:
            err_str = str(e_prov)
            last_error = e_prov
            print(f"Błąd dostawcy AI {service} ({model}): {err_str}. Próbuję kolejnego...", flush=True)
            if not _is_model_not_found_error(err_str) and _is_transient_ai_error(err_str):
                transient_candidates.append((service, cli, model))
            continue

    # Pojedynczy dodatkowy retry wyłącznie dla pierwszego kandydata przy chwilowym błędzie 503/429
    if transient_candidates:
        service, cli, model = transient_candidates[0]
        try:
            time.sleep(0.8)
            req_kwargs = {"model": model, "messages": messages, **kwargs}
            if "gemini" in model.lower() and "max_tokens" in req_kwargs:
                del req_kwargs["max_tokens"]
            if response_format:
                req_kwargs["response_format"] = response_format
            ai_response = cli.chat.completions.create(**req_kwargs)
            usage = getattr(ai_response, 'usage', None)
            if usage:
                log_api_usage(
                    user_email=user_email or "guest@speakling.ai",
                    service=service,
                    feature=feature,
                    model=model,
                    prompt_tokens=getattr(usage, 'prompt_tokens', 0) or 0,
                    completion_tokens=getattr(usage, 'completion_tokens', 0) or 0
                )
            return ai_response
        except Exception as e_retry:
            last_error = e_retry

    if last_error:
        raise last_error
    raise Exception("Wszyscy dostawcy AI zwrócili błąd.")


def hash_password(password):
    # Standard, secure salt and sha256
    salt = "ai_buddy_secret_salt_123!"
    return hashlib.sha256((password + salt).encode('utf-8')).hexdigest()

def get_audio_content_type(audio_file):
    filename = audio_file.filename.lower() if audio_file.filename else ""
    if filename.endswith(".m4a") or filename.endswith(".aac"):
        return "audio/x-m4a"
    elif filename.endswith(".mp3"):
        return "audio/mpeg"
    elif filename.endswith(".wav"):
        return "audio/wav"
    elif filename.endswith(".webm"):
        return "audio/webm"
    elif filename.endswith(".ogg"):
        return "audio/ogg"
    elif filename.endswith(".mp4"):
        return "audio/mp4"
    return audio_file.content_type or "audio/webm"


# Modele Gemini używane do zamiany mowy na tekst (w kolejności prób).
# gemini-3.5-transcribe to dedykowany model ASR (zwraca part 'audioTranscription'),
# gemini-flash-lite-latest to szybki model multimodalny jako zapas.
GEMINI_TRANSCRIBE_MODELS = [
    "gemini-3.5-transcribe",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
]
TRANSCRIBE_PROMPT = (
    "Transcribe the spoken audio verbatim in its original language(s). "
    "If the speaker mixes English with Polish words or phrases, transcribe all English and Polish words accurately as spoken. "
    "Output ONLY the plain transcription text, nothing else. "
    "No markdown, no commentary, no quotation marks. If there is no speech, output nothing."
)


def _normalize_audio_mime(mime_type):
    mime = (mime_type or "audio/webm").split(";")[0].strip().lower()
    if mime in ("audio/x-m4a", "audio/m4a"):
        return "audio/mp4"
    if mime in ("audio/x-wav", "audio/wave"):
        return "audio/wav"
    return mime


def transcribe_audio_bytes(audio_bytes, mime_type="audio/webm", user_email=None, feature="transcribe", timeout=20):
    """Zamienia mowę na tekst przez Google Gemini STT (maks. 2 modele, z limitem rozmiaru)."""
    if not audio_bytes or len(audio_bytes) > 12 * 1024 * 1024:
        return ""
    mime = _normalize_audio_mime(mime_type)

    gemini_key = GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
    if gemini_key:
        audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
        # Ograniczenie do 2 najlepszych modeli bez mnożenia 4 nieudanych prób
        for g_model in GEMINI_TRANSCRIBE_MODELS[:2]:
            try:
                parts = [{"inline_data": {"mime_type": mime, "data": audio_b64}}]
                if "transcribe" not in g_model:
                    parts.append({"text": TRANSCRIBE_PROMPT})
                payload = {"contents": [{"parts": parts}]}
                if "transcribe" not in g_model:
                    payload["generationConfig"] = {"temperature": 0.0}
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{g_model}:generateContent?key={gemini_key}"
                res = requests.post(url, json=payload, timeout=timeout)
                if not res.ok:
                    print(f"Gemini STT ({g_model}) error {res.status_code}: {res.text[:300]}", flush=True)
                    if res.status_code in (400, 401, 403):
                        return ""
                    continue
                data = res.json()
                text_chunks = []
                for cand in data.get("candidates", [])[:1]:
                    for part in (cand.get("content") or {}).get("parts", []):
                        chunk = part.get("text") or (part.get("audioTranscription") or {}).get("text") or ""
                        if chunk:
                            text_chunks.append(chunk)
                text = " ".join(text_chunks).strip()
                try:
                    usage = data.get("usageMetadata", {}) or {}
                    log_api_usage(
                        user_email=user_email or "guest@speakling.ai",
                        service="gemini",
                        feature=f"{feature}_gemini",
                        model=g_model,
                        prompt_tokens=usage.get("promptTokenCount", 0) or 0,
                        completion_tokens=usage.get("candidatesTokenCount", 0) or 0
                    )
                except Exception as e_log:
                    print(f"Error logging Gemini STT usage: {e_log}", flush=True)
                # Pusta odpowiedź przy poprawnym statusie = brak mowy; nie ma sensu pytać kolejnego modelu.
                return text
            except Exception as e_gem:
                print(f"Gemini STT ({g_model}) exception: {e_gem}", flush=True)

    return ""

SESSION_TOKEN_CACHE = {}

def _extract_session_token_from_headers():
    token = (request.headers.get("X-Session-Token") or "").strip()
    if token:
        return token
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None

def get_user_from_request():
    if 'db' not in globals() or db is None:
        return None
    token = _extract_session_token_from_headers()
    if not token:
        return None
    now = time.time()
    cached = SESSION_TOKEN_CACHE.get(token)
    if cached and cached[1] > now:
        return cached[0]
    try:
        session_ref = db.collection('sessions').document(token).get()
        if session_ref.exists:
            session_data = session_ref.to_dict()
            email = session_data.get("email")
            if email:
                if len(SESSION_TOKEN_CACHE) > 2000:
                    SESSION_TOKEN_CACHE.clear()
                SESSION_TOKEN_CACHE[token] = (email, now + 300)
            return email
    except Exception as e:
        print(f"Błąd weryfikacji sesji: {e}")
    return None


def is_admin(email):
    if not email:
        return False
    if email == 'przemek.rakotny@gmail.com':
        return True
    try:
        user_ref = db.collection('users').document(email).get()
        if user_ref.exists:
            user_data = user_ref.to_dict()
            return user_data.get("role") == "admin"
    except Exception as e:
        print(f"Error checking admin role: {e}")
    return False


@app.route("/api/admin/verify", methods=['GET'])
def admin_verify():
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"is_admin": False}), 403
    return jsonify({"is_admin": True}), 200


@app.route("/api/admin/set-preview-role", methods=['POST'])
def admin_set_preview_role():
    """Umożliwia administratorowi natychmiastowe przełączenie widoku aplikacji na rolę: starter, pro, intensive lub admin."""
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403

    req_data = request.get_json(silent=True) or {}
    role = req_data.get("role", "admin").lower().strip()
    if role not in ["admin", "starter", "pro", "intensive"]:
        return jsonify({"error": "Nieprawidłowa rola testowa"}), 400

    update_user_subscription(user_email, {
        "admin_preview_role": role
    })

    return jsonify({
        "success": True,
        "message": f"Pomyślnie przełączono tryb podglądu na: {role}",
        "subscription": get_user_subscription(user_email)
    }), 200


@app.route("/api/admin/reset-minutes", methods=['POST'])
def admin_reset_minutes():
    """Zeruje licznik wykorzystanych minut Live Orb dla administratora do celów testowych."""
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403

    update_user_subscription(user_email, {
        "live_minutes_used": 0.0
    })

    return jsonify({
        "success": True,
        "message": "Zresetowano wykorzystane minuty do 0.0 min",
        "subscription": get_user_subscription(user_email)
    }), 200


ACTIVE_MODEL_IDS = {
    "gemini-flash-lite-latest",
    "gemini-3.5-flash",
    "gemini-3.5-transcribe",
    "gemini-2.5-flash-native-audio-latest"
}

ACTIVE_PROJECT_MODELS = [
    {
        "key": "gemini_fast",
        "id": "gemini-flash-lite-latest",
        "service": "gemini",
        "name": "Gemini Flash Lite",
        "role": "Główny model tekstowy (tłumaczenia, historie, słownik, quizy)"
    },
    {
        "key": "gemini_advanced",
        "id": "gemini-3.5-flash",
        "service": "gemini",
        "name": "Gemini 3.5 Flash",
        "role": "Model zaawansowany (ewaluacja odpowiedzi i czat kontekstowy)"
    },
    {
        "key": "gemini_stt",
        "id": "gemini-3.5-transcribe",
        "service": "gemini",
        "name": "Gemini 3.5 Transcribe",
        "role": "Transkrypcja mowy na tekst (ASR / STT)"
    },
    {
        "key": "gemini_live",
        "id": "gemini-2.5-flash-native-audio-latest",
        "service": "google_gemini",
        "name": "Gemini 2.5 Flash Native Audio",
        "role": "Konwersacje głosowe w czasie rzeczywistym (Live Orb)"
    }
]


def _delete_firestore_refs_in_batches(refs):
    """Usuwa listę DocumentReference w paczkach po max 450 dokumentów."""
    if not refs or 'db' not in globals() or db is None or not hasattr(db, 'batch'):
        return 0
    deleted = 0
    for i in range(0, len(refs), 450):
        batch = db.batch()
        chunk = refs[i:i + 450]
        for ref in chunk:
            batch.delete(ref)
        batch.commit()
        deleted += len(chunk)
    return deleted


@app.route("/api/admin/verify-accounts", methods=['POST'])
def admin_verify_accounts():
    """Weryfikuje konta w kolekcji 'users' w Firestore oraz usuwa wszelkie pozostałości po nieistniejących/usuniętych kontach."""
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403

    try:
        valid_emails = set()
        invalid_user_refs = []
        users_docs = db.collection('users').stream()
        for doc in users_docs:
            u_data = doc.to_dict() or {}
            em = (u_data.get('email') or doc.id or '').strip()
            if em and '@' in em and u_data.get('password_hash'):
                valid_emails.add(em)
            else:
                invalid_user_refs.append(doc.reference)

        orphan_refs = list(invalid_user_refs)
        orphaned_emails = set()

        # Kolekcje z polem user_email
        for col_name in ['api_usage', 'vocabulary', 'stories', 'user_custom_videos']:
            for doc in db.collection(col_name).stream():
                d_data = doc.to_dict() or {}
                em = d_data.get('user_email')
                if not em or em not in valid_emails:
                    orphan_refs.append(doc.reference)
                    if em:
                        orphaned_emails.add(str(em))

        # Kolekcja sessions (pole email)
        for doc in db.collection('sessions').stream():
            d_data = doc.to_dict() or {}
            em = d_data.get('email')
            if not em or em not in valid_emails:
                orphan_refs.append(doc.reference)
                if em:
                    orphaned_emails.add(str(em))

        # Kolekcje user_settings i user_media_state (doc.id lub email/user_email)
        for col_name in ['user_settings', 'user_media_state']:
            for doc in db.collection(col_name).stream():
                d_data = doc.to_dict() or {}
                em = d_data.get('user_email') or d_data.get('email') or doc.id
                if not em or em not in valid_emails:
                    orphan_refs.append(doc.reference)
                    if em:
                        orphaned_emails.add(str(em))

        deleted_count = _delete_firestore_refs_in_batches(orphan_refs)

        return jsonify({
            "success": True,
            "verified_users_count": len(valid_emails),
            "valid_emails": sorted(list(valid_emails)),
            "orphaned_docs_deleted": deleted_count,
            "orphaned_emails_cleaned": sorted(list(orphaned_emails))
        }), 200
    except Exception as e:
        print(f"Error verifying accounts: {e}", flush=True)
        return jsonify({"error": f"Błąd weryfikacji kont: {str(e)}"}), 500


@app.route("/api/admin/verify-models", methods=['POST'])
def admin_verify_models():
    """Weryfikuje aktywne modele językowe w projekcie i usuwa z api_usage wpisy dotyczące wycofanych modeli."""
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403

    try:
        legacy_refs = []
        removed_models = set()
        for doc in db.collection('api_usage').stream():
            us_data = doc.to_dict() or {}
            m_name = us_data.get('model')
            if not m_name or m_name not in ACTIVE_MODEL_IDS:
                legacy_refs.append(doc.reference)
                if m_name:
                    removed_models.add(str(m_name))

        deleted_legacy = _delete_firestore_refs_in_batches(legacy_refs)

        return jsonify({
            "success": True,
            "active_models": ACTIVE_PROJECT_MODELS,
            "legacy_docs_deleted": deleted_legacy,
            "legacy_models_removed": sorted(list(removed_models))
        }), 200
    except Exception as e:
        print(f"Error verifying models: {e}", flush=True)
        return jsonify({"error": f"Błąd weryfikacji modeli: {str(e)}"}), 500


@app.route("/api/admin/users/<target_email>", methods=['DELETE'])
def admin_delete_user(target_email):
    """Usuwa wskazane konto użytkownika z Firestore wraz ze wszystkimi powiązanymi danymi."""
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień administratora"}), 403

    target_email = (target_email or "").strip()
    if not target_email:
        return jsonify({"error": "Brak adresu e-mail"}), 400
    if target_email == user_email or target_email == "przemek.rakotny@gmail.com":
        return jsonify({"error": "Nie można usunąć głównego konta administratora."}), 400

    try:
        refs_to_delete = [
            db.collection('users').document(target_email),
            db.collection('user_settings').document(target_email),
            db.collection('user_media_state').document(target_email)
        ]
        for col_name in ['api_usage', 'vocabulary', 'stories', 'user_custom_videos']:
            for doc in db.collection(col_name).where('user_email', '==', target_email).stream():
                refs_to_delete.append(doc.reference)
        for doc in db.collection('sessions').where('email', '==', target_email).stream():
            refs_to_delete.append(doc.reference)

        deleted_count = _delete_firestore_refs_in_batches(refs_to_delete)
        return jsonify({
            "success": True,
            "deleted_email": target_email,
            "deleted_docs_count": deleted_count
        }), 200
    except Exception as e:
        print(f"Error deleting user {target_email}: {e}", flush=True)
        return jsonify({"error": f"Błąd usuwania konta: {str(e)}"}), 500


@app.route("/api/admin/stats", methods=['GET'])
def admin_stats():
    user_email = get_user_from_request()
    if not user_email or not is_admin(user_email):
        return jsonify({"error": "Brak uprawnień"}), 403

    try:
        users_list = []
        valid_emails = set()
        users_docs = db.collection('users').get()
        for doc in users_docs:
            u_data = doc.to_dict() or {}
            em = (u_data.get('email') or doc.id or '').strip()
            if em and '@' in em and u_data.get('password_hash'):
                valid_emails.add(em)
                users_list.append({
                    'email': em,
                    'full_name': u_data.get('full_name', ''),
                    'created_at': str(u_data.get('created_at', ''))
                })

        usage_list = []
        usage_docs = db.collection('api_usage').get()
        for doc in usage_docs:
            us_data = doc.to_dict() or {}
            u_em = us_data.get('user_email')
            m_name = us_data.get('model')
            # Zwracaj wyłącznie dane dla istniejących w Firestore kont i aktywnych w projekcie modeli
            if not u_em or u_em not in valid_emails:
                continue
            if not m_name or m_name not in ACTIVE_MODEL_IDS:
                continue
            if 'timestamp' in us_data and us_data['timestamp']:
                if hasattr(us_data['timestamp'], 'isoformat'):
                    us_data['timestamp'] = us_data['timestamp'].isoformat()
                else:
                    us_data['timestamp'] = str(us_data['timestamp'])
            usage_list.append(us_data)

        vocab_counts = {}
        vocab_docs = db.collection('vocabulary').get()
        for doc in vocab_docs:
            v_data = doc.to_dict() or {}
            u_email = v_data.get('user_email')
            if u_email and u_email in valid_emails:
                vocab_counts[u_email] = vocab_counts.get(u_email, 0) + 1

        story_counts = {}
        story_docs = db.collection('stories').get()
        for doc in story_docs:
            s_data = doc.to_dict() or {}
            u_email = s_data.get('user_email')
            if u_email and u_email in valid_emails:
                story_counts[u_email] = story_counts.get(u_email, 0) + 1

        return jsonify({
            'users': users_list,
            'usage': usage_list,
            'vocab_counts': vocab_counts,
            'story_counts': story_counts,
            'active_models': ACTIVE_PROJECT_MODELS,
            'current_models': {
                'gemini_fast': "gemini-flash-lite-latest",
                'gemini_advanced': "gemini-3.5-flash",
                'gemini_stt': "gemini-3.5-transcribe",
                'gemini_live': "gemini-2.5-flash-native-audio-latest"
            }
        }), 200
    except Exception as e:
        print(f"Error fetching admin stats: {e}")
        return jsonify({"error": f"Błąd pobierania statystyk: {str(e)}"}), 500


# ==========================================
# HYBRID TIERED SUBSCRIPTION & FAIR USAGE SYSTEM
# ==========================================

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_PUBLISHABLE_KEY = os.getenv("STRIPE_PUBLISHABLE_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
APP_URL = os.getenv("APP_URL", "https://przemokoduje.com/speakling").strip()

if STRIPE_SECRET_KEY:
    try:
        stripe.api_key = STRIPE_SECRET_KEY
    except Exception as stripe_init_err:
        print(f"Błąd inicjalizacji klucza Stripe: {stripe_init_err}")

# Definicje pakietów subskrypcyjnych (Fair Usage Tiered SaaS)
SUBSCRIPTION_PLANS = {
    "starter": {
        "id": "starter",
        "name": "Starter (Free)",
        "price_pln": 0,
        "billing_period": "darmowy na zawsze",
        "live_minutes_limit": 5.0,  # 5 minut demo na start
        "trial_days": 0,
        "can_access_mastery": False,
        "can_access_media": False,
        "can_access_industry_modes": False,
        "can_buy_topup": False,
        "tts_model": "edge_tts",
        "features": [
            "Nieograniczone czytanie historii",
            "Interaktywny słownik (Word Bank)",
            "Fiszki i podstawowe quizy powtórkowe",
            "1 krótka sesja demo Live Chat (5 min na start)",
            "Synteza mowy modelami ekonomicznymi (Edge TTS)"
        ]
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "price_pln": 49,
        "billing_period": "49 zł / miesięcznie",
        "live_minutes_limit": 150.0,  # 150 minut Live Orb miesięcznie
        "trial_days": 7,
        "can_access_mastery": True,
        "can_access_media": True,
        "can_access_industry_modes": False,
        "can_buy_topup": True,
        "tts_model": "premium",
        "features": [
            "Wszystko z planu Starter",
            "150 minut rozmów głosowych Live Orb miesięcznie",
            "Pełny dostęp do modułu Mastery Path (3-etapowy trening)",
            "Media Buddy (analiza i nauka z filmami YouTube)",
            "Inteligentne raporty postępów i nielimitowany eksport słownictwa",
            "Wysokiej jakości synteza głosu lektora",
            "7-dniowy darmowy okres próbny (Trial)"
        ]
    },
    "intensive": {
        "id": "intensive",
        "name": "Intensive / Fluency",
        "price_pln": 99,
        "billing_period": "99 zł / miesięcznie",
        "live_minutes_limit": 400.0,  # 400 minut Live Orb miesięcznie
        "trial_days": 7,
        "can_access_mastery": True,
        "can_access_media": True,
        "can_access_industry_modes": True,
        "can_buy_topup": True,
        "tts_model": "premium",
        "features": [
            "Wszystko z planu Pro (Mastery Path + Media Buddy + Eksport)",
            "400 minut rozmów głosowych Live Orb miesięcznie",
            "Dedykowane symulacje branżowe (Business English, Tech Interview)",
            "Opcja dokupienia paczki dodatkowych 60 minut (+29 zł)",
            "Najwyższy priorytet połączeń i najnowsze modele audio",
            "7-dniowy darmowy okres próbny (Trial)"
        ]
    }
}


def get_user_subscription(email):
    """Pobiera lub inicjalizuje stan subskrypcji użytkownika z bazy danych."""
    if not email:
        return {
            "tier": "starter",
            "status": "free",
            "name": SUBSCRIPTION_PLANS["starter"]["name"],
            "live_minutes_used": 0.0,
            "live_minutes_limit": SUBSCRIPTION_PLANS["starter"]["live_minutes_limit"],
            "extra_live_minutes": 0.0,
            "minutes_remaining": SUBSCRIPTION_PLANS["starter"]["live_minutes_limit"],
            "total_minutes_allowed": SUBSCRIPTION_PLANS["starter"]["live_minutes_limit"],
            "can_access_mastery": False,
            "can_access_media": False,
            "can_access_industry_modes": False,
            "can_buy_topup": False,
            "trial_ends_at": None,
            "current_period_end": None,
            "is_admin": False
        }

    admin = is_admin(email)
    user_data = {}
    try:
        user_ref = db.collection('users').document(email).get()
        if user_ref.exists:
            user_data = user_ref.to_dict() or {}
    except Exception as e:
        print(f"Błąd odczytu subskrypcji dla {email}: {e}")

    sub_data = user_data.get('subscription') or {}

    # Tryb symulacji roli przez administratora (np. testowanie Starter / Pro / Intensive)
    preview_role = sub_data.get('admin_preview_role')  # 'starter', 'pro', 'intensive' lub 'admin'/None
    effective_admin = admin and (not preview_role or preview_role == 'admin')

    if admin and preview_role and preview_role in SUBSCRIPTION_PLANS:
        tier = preview_role
    else:
        tier = sub_data.get('tier') or ('intensive' if admin else 'starter')

    if tier not in SUBSCRIPTION_PLANS:
        tier = 'starter'

    plan = SUBSCRIPTION_PLANS[tier]

    if admin and preview_role:
        if preview_role == 'starter':
            status = 'free'
        elif preview_role in ['pro', 'intensive']:
            status = 'trialing' if not sub_data.get('stripe_subscription_id') else 'active'
        else:
            status = 'active'
    else:
        status = sub_data.get('status') or ('active' if effective_admin else 'free')

    # Sprawdzenie czy 7-dniowy okres próbny nie wygasł (tylko w normalnym trybie)
    trial_ends_at = sub_data.get('trial_ends_at')
    if status == 'trialing' and trial_ends_at and not (admin and preview_role):
        try:
            t_end = datetime.fromisoformat(trial_ends_at) if isinstance(trial_ends_at, str) else trial_ends_at
            if datetime.utcnow() > t_end and not sub_data.get('stripe_subscription_id'):
                status = 'expired'
                tier = 'starter'
                plan = SUBSCRIPTION_PLANS['starter']
        except Exception as date_err:
            print(f"Błąd parsowania daty końca triala: {date_err}")

    live_minutes_used = float(sub_data.get('live_minutes_used', 0.0))
    extra_live_minutes = float(sub_data.get('extra_live_minutes', 0.0))

    if effective_admin and tier == 'intensive':
        live_minutes_limit = 99999.0
    elif admin and preview_role:
        live_minutes_limit = float(plan['live_minutes_limit'])
    else:
        live_minutes_limit = float(sub_data.get('live_minutes_limit', plan['live_minutes_limit']))

    total_allowed = live_minutes_limit + extra_live_minutes
    minutes_remaining = max(0.0, round(total_allowed - live_minutes_used, 2))

    return {
        "tier": tier,
        "status": status,
        "name": plan["name"],
        "price_pln": plan["price_pln"],
        "live_minutes_used": round(live_minutes_used, 2),
        "live_minutes_limit": live_minutes_limit,
        "extra_live_minutes": round(extra_live_minutes, 2),
        "minutes_remaining": minutes_remaining,
        "total_minutes_allowed": round(total_allowed, 2),
        "can_access_mastery": plan["can_access_mastery"] or effective_admin,
        "can_access_media": plan["can_access_media"] or effective_admin,
        "can_access_industry_modes": plan["can_access_industry_modes"] or effective_admin,
        "can_buy_topup": plan["can_buy_topup"] or effective_admin,
        "trial_ends_at": str(trial_ends_at) if trial_ends_at else None,
        "has_used_trial": bool(sub_data.get('has_used_trial', False)),
        "current_period_end": str(sub_data.get('current_period_end', '')),
        "stripe_customer_id": sub_data.get('stripe_customer_id'),
        "has_stripe_subscription": bool(sub_data.get('stripe_subscription_id')),
        "processed_sessions": sub_data.get('processed_sessions') or [],
        "is_admin": admin,
        "effective_admin": effective_admin,
        "admin_preview_role": preview_role or 'admin'
    }


def update_user_subscription(email, updates):
    """Aktualizuje dane subskrypcyjne użytkownika w bazie."""
    if not email or 'db' not in globals() or db is None:
        return
    try:
        user_ref = db.collection('users').document(email).get()
        user_data = user_ref.to_dict() if user_ref.exists else {}
        sub = user_data.get('subscription') or {}
        sub.update(updates)
        db.collection('users').document(email).set({'subscription': sub}, merge=True)
    except Exception as e:
        print(f"Błąd aktualizacji subskrypcji użytkownika {email}: {e}")


@app.route("/api/subscription/status", methods=['GET'])
def get_subscription_status():
    """Zwraca bieżący stan subskrypcji zalogowanego użytkownika oraz konfigurację planów."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({
            "subscription": get_user_subscription(None),
            "plans": SUBSCRIPTION_PLANS,
            "stripe_configured": bool(STRIPE_SECRET_KEY)
        }), 200

    sub = get_user_subscription(user_email)
    return jsonify({
        "subscription": sub,
        "plans": SUBSCRIPTION_PLANS,
        "stripe_configured": bool(STRIPE_SECRET_KEY),
        "stripe_publishable_key": STRIPE_PUBLISHABLE_KEY
    }), 200


@app.route("/api/subscription/track-live-time", methods=['POST'])
def track_subscription_live_time():
    """Śledzi czas trwania sesji Live i odlicza minuty z twardego limitu w czasie rzeczywistym."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    req_data = request.get_json(silent=True) or {}

    seconds = float(req_data.get("duration_seconds", 0) or 0)
    minutes = float(req_data.get("minutes", 0) or 0)
    if seconds > 0:
        minutes += seconds / 60.0
    minutes = max(0.0, min(minutes, 30.0))

    if minutes <= 0:
        sub = get_user_subscription(user_email)
        return jsonify({
            "success": True,
            "minutes_used": sub["live_minutes_used"],
            "minutes_remaining": sub["minutes_remaining"],
            "quota_exceeded": sub["minutes_remaining"] <= 0
        }), 200

    sub = get_user_subscription(user_email)
    new_used = round(sub.get("live_minutes_used", 0.0) + minutes, 2)
    update_user_subscription(user_email, {"live_minutes_used": new_used})
    
    updated_sub = get_user_subscription(user_email)
    return jsonify({
        "success": True,
        "minutes_used": updated_sub["live_minutes_used"],
        "minutes_remaining": updated_sub["minutes_remaining"],
        "total_minutes_allowed": updated_sub["total_minutes_allowed"],
        "quota_exceeded": updated_sub["minutes_remaining"] <= 0
    }), 200


@app.route("/api/stripe/create-checkout-session", methods=['POST'])
def create_stripe_checkout_session():
    """Tworzy sesję Stripe Checkout dla planu Pro, Intensive (z 7-dniowym trialem) lub doładowania Top-up."""
    user_email = get_user_from_request()
    req_data = request.get_json(silent=True) or {}
    if not user_email:
        user_email = req_data.get("user_email")
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie, aby rozpocząć subskrypcję."}), 401

    plan = req_data.get("plan", "pro").lower().strip()
    return_url = req_data.get("return_url") or APP_URL
    sub = get_user_subscription(user_email)

    # 1. Sprawdzenie uprawnień do zakupu Top-up (tylko Pro oraz Intensive)
    if plan == "topup_60" and not sub.get("can_buy_topup"):
        return jsonify({
            "error": "Paczka dodatkowych 60 minut jest dostępna dla subskrybentów planu Pro i Intensive. Uaktualnij pakiet, aby móc dokupować minuty."
        }), 400

    # 2. Bezpieczna obsługa przejścia na plan Starter (downgrade)
    if plan == "starter":
        if sub.get("has_stripe_subscription") and STRIPE_SECRET_KEY:
            return jsonify({
                "action_required": "portal",
                "error": "Posiadasz aktywną subskrypcję Stripe. Aby powrócić do planu Starter, anuluj subskrypcję w Portalu Klienta Stripe."
            }), 400
        else:
            update_user_subscription(user_email, {
                "tier": "starter",
                "status": "free",
                "live_minutes_limit": SUBSCRIPTION_PLANS["starter"]["live_minutes_limit"],
                "trial_ends_at": None
            })
            return jsonify({
                "demo_mode": True,
                "success": True,
                "message": "Pomyślnie przełączono na bezpłatny plan Starter.",
                "subscription": get_user_subscription(user_email)
            }), 200

    # Tryb testowy dozwolony WYŁĄCZNIE dla administratora, gdy Stripe nie jest skonfigurowany
    if not STRIPE_SECRET_KEY:
        if not is_admin(user_email):
            return jsonify({"error": "Bramka płatności Stripe nie jest obecnie skonfigurowana na serwerze."}), 503
        now = datetime.utcnow()
        if plan == "topup_60":
            current_extra = sub.get("extra_live_minutes", 0.0)
            update_user_subscription(user_email, {
                "extra_live_minutes": current_extra + 60.0
            })
            return jsonify({
                "demo_mode": True,
                "success": True,
                "message": "Pomyślnie dodano 60 minut rozmów Live Orb do Twojego konta!",
                "subscription": get_user_subscription(user_email)
            }), 200
        else:
            target_plan = plan if plan in SUBSCRIPTION_PLANS and plan != "starter" else "pro"
            trial_end = (now + timedelta(days=7)).isoformat()
            limit = SUBSCRIPTION_PLANS[target_plan]["live_minutes_limit"]
            update_user_subscription(user_email, {
                "tier": target_plan,
                "status": "trialing",
                "trial_ends_at": trial_end,
                "live_minutes_limit": limit,
                "billing_cycle_start": now.isoformat()
            })
            return jsonify({
                "demo_mode": True,
                "success": True,
                "message": f"Aktywowano 7-dniowy darmowy okres próbny pakietu {SUBSCRIPTION_PLANS[target_plan]['name']}!",
                "subscription": get_user_subscription(user_email)
            }), 200

    try:
        stripe_sec = os.getenv("STRIPE_SECRET_KEY", STRIPE_SECRET_KEY).strip()
        if stripe_sec:
            stripe.api_key = stripe_sec

        customer_kwargs = {}
        stripe_customer_id = sub.get("stripe_customer_id")
        if stripe_customer_id:
            try:
                stripe.Customer.retrieve(stripe_customer_id)
                customer_kwargs["customer"] = stripe_customer_id
            except Exception as cust_err:
                print(f"Stripe: Klient {stripe_customer_id} nie istnieje w obecnym środowisku Stripe: {cust_err}")
                customer_kwargs["customer_email"] = user_email
        else:
            customer_kwargs["customer_email"] = user_email

        is_embedded = req_data.get("embedded", True)

        if plan == "topup_60":
            # Jednorazowa paczka 60 minut (29 zł)
            session_kwargs = {
                "mode": "payment",
                **customer_kwargs,
                "line_items": [{
                    "price_data": {
                        "currency": "pln",
                        "product_data": {
                            "name": "Paczka dodatkowych 60 minut Live Orb",
                            "description": "Jednorazowe doładowanie 60 minut rozmów z lektorem AI w Speakling"
                        },
                        "unit_amount": 2900  # 29.00 PLN
                    },
                    "quantity": 1
                }],
                "metadata": {
                    "user_email": user_email,
                    "plan": "topup_60",
                    "extra_minutes": "60"
                }
            }
            if is_embedded:
                session_kwargs["ui_mode"] = "embedded_page"
                session_kwargs["return_url"] = f"{return_url}?payment=success&topup=60&session_id={{CHECKOUT_SESSION_ID}}"
            else:
                session_kwargs["success_url"] = f"{return_url}?payment=success&topup=60&session_id={{CHECKOUT_SESSION_ID}}"
                session_kwargs["cancel_url"] = f"{return_url}?payment=cancelled"

            session = stripe.checkout.Session.create(**session_kwargs)
        else:
            # Subskrypcja z 7-dniowym darmowym okresem próbnym (wymagana autoryzacja karty)
            target_plan = plan if plan in ["pro", "intensive"] else "pro"
            plan_info = SUBSCRIPTION_PLANS[target_plan]
            unit_amount = plan_info["price_pln"] * 100
            has_used_trial = bool(sub.get("has_used_trial"))

            sub_params = {
                "metadata": {
                    "user_email": user_email,
                    "plan": target_plan
                }
            }
            # Użytkownik otrzymuje 7 dni darmowego triala przy pierwszej subskrypcji
            if not has_used_trial:
                sub_params["trial_period_days"] = 7

            session_kwargs = {
                "mode": "subscription",
                **customer_kwargs,
                "payment_method_collection": "always",
                "subscription_data": sub_params,
                "line_items": [{
                    "price_data": {
                        "currency": "pln",
                        "product_data": {
                            "name": f"Speakling {plan_info['name']}",
                            "description": (
                                f"{plan_info['name']} — 7 dni darmowego okresu próbnego za 0 zł (następnie {plan_info['price_pln']} zł/miesiąc)"
                                if not has_used_trial
                                else f"{plan_info['name']} — {plan_info['price_pln']} zł/miesiąc"
                            )
                        },
                        "unit_amount": unit_amount,
                        "recurring": {"interval": "month"}
                    },
                    "quantity": 1
                }],
                "metadata": {
                    "user_email": user_email,
                    "plan": target_plan
                }
            }
            if is_embedded:
                session_kwargs["ui_mode"] = "embedded_page"
                session_kwargs["return_url"] = f"{return_url}?payment=success&plan={target_plan}&session_id={{CHECKOUT_SESSION_ID}}"
            else:
                session_kwargs["success_url"] = f"{return_url}?payment=success&plan={target_plan}&session_id={{CHECKOUT_SESSION_ID}}"
                session_kwargs["cancel_url"] = f"{return_url}?payment=cancelled"

            session = stripe.checkout.Session.create(**session_kwargs)

        return jsonify({
            "client_secret": session.client_secret,
            "checkout_url": session.url,
            "session_id": session.id,
            "publishable_key": os.getenv("STRIPE_PUBLISHABLE_KEY", STRIPE_PUBLISHABLE_KEY).strip()
        }), 200

    except Exception as e:
        print(f"Stripe Checkout Error: {e}")
        return jsonify({"error": f"Błąd tworzenia płatności Stripe: {str(e)}"}), 500


@app.route("/api/stripe/verify-session", methods=['POST'])
def verify_stripe_session():
    """Weryfikuje sesję Checkout po powrocie z bramki Stripe i natychmiast aktywuje pakiet użytkownika."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    req_data = request.get_json(silent=True) or {}
    session_id = req_data.get("session_id", "").strip()

    stripe_sec = os.getenv("STRIPE_SECRET_KEY", STRIPE_SECRET_KEY).strip()
    if not session_id or not stripe_sec:
        return jsonify({"success": False, "message": "Brak sesji do weryfikacji lub brak klucza Stripe"}), 400

    try:
        stripe.api_key = stripe_sec
        session = stripe.checkout.Session.retrieve(session_id)
        sess_status = getattr(session, "status", None)
        pay_status = getattr(session, "payment_status", None)
        if sess_status != "complete" and pay_status not in ("paid", "no_payment_required"):
            return jsonify({"success": False, "error": "Sesja płatności nie została jeszcze opłacona."}), 400
        email = (session.metadata.get("user_email") if getattr(session, "metadata", None) else None) or user_email or (session.customer_details.email if session.customer_details else None)
        if email and email.lower() != user_email.lower() and not is_admin(user_email):
            return jsonify({"success": False, "error": "Sesja płatności nie należy do tego konta."}), 403
        plan = (session.metadata.get("plan", "pro") if getattr(session, "metadata", None) else "pro")

        if email:
            sub = get_user_subscription(email)
            processed = list(sub.get("processed_sessions") or [])

            # Idempotency check: zapobieganie podwójnemu naliczeniu minut (np. verify-session + webhook)
            if session_id in processed:
                print(f"Stripe: Sesja {session_id} została już wcześniej przetworzona dla {email}. Pomijam duplikat.", flush=True)
                return jsonify({
                    "success": True,
                    "already_processed": True,
                    "plan": plan,
                    "subscription": sub
                }), 200

            processed.append(session_id)
            processed = processed[-50:]  # pamiętamy do 50 ostatnich sesji

            now = datetime.utcnow()
            if plan == "topup_60":
                current_extra = sub.get("extra_live_minutes", 0.0)
                update_user_subscription(email, {
                    "extra_live_minutes": current_extra + 60.0,
                    "stripe_customer_id": session.customer,
                    "processed_sessions": processed
                })
            else:
                target_plan = plan if plan in ["pro", "intensive"] else "pro"
                trial_end = (now + timedelta(days=7)).isoformat()
                limit = SUBSCRIPTION_PLANS[target_plan]["live_minutes_limit"]
                sub_status = "trialing" if session.subscription else "active"

                # Pobranie precyzyjnych szczegółów ze Stripe Subscription
                if session.subscription:
                    try:
                        stripe_sub = stripe.Subscription.retrieve(session.subscription)
                        sub_status = stripe_sub.status
                        if stripe_sub.trial_end:
                            trial_end = datetime.fromtimestamp(stripe_sub.trial_end).isoformat()
                    except Exception as sub_err:
                        print(f"Stripe verify: Nie udało się pobrać subskrypcji {session.subscription}: {sub_err}")

                update_user_subscription(email, {
                    "tier": target_plan,
                    "status": sub_status,
                    "trial_ends_at": trial_end,
                    "has_used_trial": True,
                    "live_minutes_limit": limit,
                    "stripe_customer_id": session.customer,
                    "stripe_subscription_id": session.subscription,
                    "billing_cycle_start": now.isoformat(),
                    "processed_sessions": processed
                })

            return jsonify({
                "success": True,
                "plan": plan,
                "subscription": get_user_subscription(email)
            }), 200

        return jsonify({"success": False, "error": "Nie odnaleziono adresu email sesji"}), 400

    except Exception as e:
        print(f"Błąd weryfikacji sesji Stripe: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/stripe/create-portal-session", methods=['POST'])
def create_stripe_portal_session():
    """Otwiera Stripe Customer Portal do zarządzania płatnościami, kartą i fakturami."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401

    sub = get_user_subscription(user_email)
    customer_id = sub.get("stripe_customer_id")
    stripe_sec = os.getenv("STRIPE_SECRET_KEY", STRIPE_SECRET_KEY).strip()

    if not stripe_sec or not customer_id:
        return jsonify({
            "error": "Brak podpiętego klienta Stripe dla tego konta.",
            "message": "Nie odnaleziono aktywnego identyfikatora klienta Stripe. Możesz zarządzać planem bezpośrednio w aplikacji."
        }), 400

    try:
        stripe.api_key = stripe_sec
        portal_session = stripe.billing_portal.Session.create(
            customer=customer_id,
            return_url=APP_URL
        )
        return jsonify({"portal_url": portal_session.url}), 200
    except Exception as e:
        print(f"Stripe Portal Error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/stripe/webhook", methods=['POST'])
def stripe_webhook():
    """Obsługuje zdarzenia Stripe Webhook (potwierdzenie płatności, odnowienia, anulowanie subskrypcji)."""
    payload = request.data
    sig_header = request.headers.get("Stripe-Signature", "")

    stripe_sec = os.getenv("STRIPE_SECRET_KEY", STRIPE_SECRET_KEY).strip()
    stripe_wh_sec = os.getenv("STRIPE_WEBHOOK_SECRET", STRIPE_WEBHOOK_SECRET).strip()

    if stripe_sec:
        stripe.api_key = stripe_sec

    if stripe_wh_sec:
        try:
            event = stripe.Webhook.construct_event(payload, sig_header, stripe_wh_sec)
        except Exception as e:
            print(f"Błąd weryfikacji podpisu Stripe Webhook: {e}")
            return jsonify({"error": "Nieprawidłowy podpis"}), 400
    else:
        print("ODRZUCONO Stripe Webhook: brak STRIPE_WEBHOOK_SECRET w środowisku.", flush=True)
        return jsonify({"error": "Stripe webhook secret nie jest skonfigurowany"}), 503

    event_type = event.get("type", "")
    data_object = event.get("data", {}).get("object", {})

    print(f"Stripe Webhook odebrany: {event_type}")

    if event_type == "checkout.session.completed":
        email = data_object.get("metadata", {}).get("user_email") or (data_object.get("customer_details", {}) or {}).get("email")
        plan = data_object.get("metadata", {}).get("plan", "pro")
        customer_id = data_object.get("customer")
        subscription_id = data_object.get("subscription")
        session_id = data_object.get("id")

        if email:
            sub = get_user_subscription(email)
            processed = list(sub.get("processed_sessions") or [])

            # Idempotency check: jeśli sesja została już rozliczona przez verify-session na powrocie
            if session_id and session_id in processed:
                print(f"Stripe Webhook: sesja {session_id} została już przetworzona w verify-session. Pomijam powtórne dodanie minut.", flush=True)
                return jsonify({"received": True, "already_processed": True}), 200

            if session_id:
                processed.append(session_id)
                processed = processed[-50:]

            now = datetime.utcnow()
            if plan == "topup_60":
                current_extra = sub.get("extra_live_minutes", 0.0)
                update_user_subscription(email, {
                    "extra_live_minutes": current_extra + 60.0,
                    "stripe_customer_id": customer_id,
                    "processed_sessions": processed
                })
            else:
                target_plan = plan if plan in ["pro", "intensive"] else "pro"
                trial_end = (now + timedelta(days=7)).isoformat()
                limit = SUBSCRIPTION_PLANS[target_plan]["live_minutes_limit"]
                sub_status = "trialing" if subscription_id else "active"

                if subscription_id:
                    try:
                        stripe_sub = stripe.Subscription.retrieve(subscription_id)
                        sub_status = stripe_sub.status
                        if stripe_sub.trial_end:
                            trial_end = datetime.fromtimestamp(stripe_sub.trial_end).isoformat()
                    except Exception as sub_err:
                        print(f"Stripe Webhook: nie udało się pobrać subskrypcji {subscription_id}: {sub_err}")

                update_user_subscription(email, {
                    "tier": target_plan,
                    "status": sub_status,
                    "trial_ends_at": trial_end,
                    "has_used_trial": True,
                    "live_minutes_limit": limit,
                    "stripe_customer_id": customer_id,
                    "stripe_subscription_id": subscription_id,
                    "billing_cycle_start": now.isoformat(),
                    "processed_sessions": processed
                })

    elif event_type in ["customer.subscription.updated", "customer.subscription.deleted"]:
        subscription_id = data_object.get("id")
        customer_id = data_object.get("customer")
        status = data_object.get("status")  # active, trialing, past_due, canceled
        current_period_end = data_object.get("current_period_end")

        # Szukamy użytkownika po stripe_customer_id lub stripe_subscription_id
        if 'db' in globals() and db is not None:
            try:
                users_matching = []
                if customer_id:
                    users_matching = list(db.collection('users').where('subscription.stripe_customer_id', '==', customer_id).limit(1).get())
                if not users_matching and subscription_id:
                    users_matching = list(db.collection('users').where('subscription.stripe_subscription_id', '==', subscription_id).limit(1).get())

                for u_doc in users_matching:
                    u_email = u_doc.id
                    updates = {"status": status}
                    if current_period_end:
                        updates["current_period_end"] = str(datetime.fromtimestamp(current_period_end))
                    if status in ["canceled", "unpaid"]:
                        updates["tier"] = "starter"
                        updates["live_minutes_limit"] = SUBSCRIPTION_PLANS["starter"]["live_minutes_limit"]
                    update_user_subscription(u_email, updates)
            except Exception as find_err:
                print(f"Błąd wyszukiwania użytkownika po Stripe customer/subscription ID: {find_err}")

    elif event_type == "invoice.payment_succeeded":
        # Miesięczne odnowienie — resetujemy wykorzystane minuty
        customer_id = data_object.get("customer")
        subscription_id = data_object.get("subscription")
        if 'db' in globals() and db is not None:
            try:
                users_matching = []
                if customer_id:
                    users_matching = list(db.collection('users').where('subscription.stripe_customer_id', '==', customer_id).limit(1).get())
                if not users_matching and subscription_id:
                    users_matching = list(db.collection('users').where('subscription.stripe_subscription_id', '==', subscription_id).limit(1).get())

                for u_doc in users_matching:
                    u_email = u_doc.id
                    update_user_subscription(u_email, {
                        "live_minutes_used": 0.0,
                        "status": "active",
                        "billing_cycle_start": datetime.utcnow().isoformat()
                    })
            except Exception as renew_err:
                print(f"Błąd resetu limitu minut przy odnowieniu faktury: {renew_err}")

    return jsonify({"received": True}), 200


@app.route("/api/subscription/simulate-activate", methods=['POST'])
def simulate_activate_subscription():
    """Umożliwia bezpieczne przełączenie na Starter; wyższe pakiety/reset limitów tylko dla administratora."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    req_data = request.get_json(silent=True) or {}

    tier = req_data.get("tier", "starter").lower().strip()
    if tier not in SUBSCRIPTION_PLANS:
        return jsonify({"error": "Nieznany pakiet subskrypcyjny"}), 400

    admin_user = is_admin(user_email)
    if tier != "starter" and not admin_user:
        return jsonify({"error": "Aktywacja płatnego pakietu wymaga opłacenia subskrypcji przez Stripe."}), 403

    plan_info = SUBSCRIPTION_PLANS[tier]
    now = datetime.utcnow()
    trial_end = (now + timedelta(days=7)).isoformat() if (admin_user and plan_info.get("trial_days")) else None

    updates = {
        "tier": tier,
        "status": "trialing" if trial_end else ("free" if tier == "starter" else "active"),
        "trial_ends_at": trial_end,
        "live_minutes_limit": plan_info["live_minutes_limit"],
        "billing_cycle_start": now.isoformat()
    }
    if admin_user:
        updates["live_minutes_used"] = 0.0

    update_user_subscription(user_email, updates)

    return jsonify({
        "success": True,
        "message": f"Pomyślnie zaktualizowano pakiet do: {plan_info['name']}",
        "subscription": get_user_subscription(user_email)
    }), 200


@app.route("/api/register", methods=['POST'])
def register():
    if 'db' not in globals() or db is None:
        return jsonify({"error": "Database is not available"}), 500
    client_ip = get_client_ip()
    ok_ip, retry_ip = check_rate_limit(f"reg_ip:{client_ip}", 5, 86400)
    if not ok_ip:
        return jsonify({"error": f"Too many accounts created from this network. Try again later ({retry_ip}s)."}), 429
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    full_name = data.get("full_name", "").strip()

    if not email or not password or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"error": "Valid email and password are required"}), 400

    try:
        # Sprawdź czy użytkownik istnieje
        user_ref = db.collection('users').document(email).get()
        if user_ref.exists:
            return jsonify({"error": "An account with this email already exists."}), 400

        # Zapisz użytkownika
        pw_hash = hash_password(password)
        now_iso = datetime.utcnow().isoformat()
        init_sub = {
            'tier': 'starter',
            'status': 'free',
            'live_minutes_used': 0.0,
            'live_minutes_limit': SUBSCRIPTION_PLANS['starter']['live_minutes_limit'],
            'extra_live_minutes': 0.0,
            'billing_cycle_start': now_iso
        }
        db.collection('users').document(email).set({
            'email': email,
            'full_name': full_name,
            'password_hash': pw_hash,
            'created_at': firestore.SERVER_TIMESTAMP,
            'subscription': init_sub
        })

        # Utwórz sesję
        token = secrets.token_hex(32)
        db.collection('sessions').document(token).set({
            'email': email,
            'created_at': firestore.SERVER_TIMESTAMP
        })

        return jsonify({
            "token": token, 
            "email": email, 
            "full_name": full_name,
            "subscription": get_user_subscription(email)
        }), 201
    except Exception as e:
        print(f"Błąd rejestracji: {e}")
        return jsonify({"error": f"Server error during registration: {e}"}), 500

@app.route("/api/login", methods=['POST'])
def login():
    if 'db' not in globals() or db is None:
        return jsonify({"error": "Database is not available"}), 500
    client_ip = get_client_ip()
    ok_ip, retry_ip = check_rate_limit(f"login_ip:{client_ip}", 25, 600)
    if not ok_ip:
        return jsonify({"error": f"Too many login attempts. Please wait {retry_ip} seconds."}), 429
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    try:
        user_ref = db.collection('users').document(email).get()
        if not user_ref.exists:
            return jsonify({"error": "No account found with this email address."}), 401

        user_data = user_ref.to_dict()
        pw_hash = hash_password(password)

        if user_data.get("password_hash") != pw_hash:
            return jsonify({"error": "That password doesn't match. Please try again."}), 401

        # Utwórz sesję
        token = secrets.token_hex(32)
        db.collection('sessions').document(token).set({
            'email': email,
            'created_at': firestore.SERVER_TIMESTAMP
        })

        sub = get_user_subscription(email)
        admin = is_admin(email)
        return jsonify({
            "token": token, 
            "email": email, 
            "full_name": user_data.get("full_name", ""),
            "avatar_url": user_data.get("avatar_url") or user_data.get("photo_url") or user_data.get("picture"),
            "is_admin": admin,
            "subscription": sub
        }), 200
    except Exception as e:
        print(f"Błąd logowania: {e}")
        return jsonify({"error": f"Server error during login: {e}"}), 500


@app.route("/api/auth/firebase", methods=['POST'])
def firebase_oauth_login():
    """Weryfikuje Firebase ID Token (Google, Facebook, LinkedIn OIDC) i zakłada standardową sesję Speakling."""
    if 'db' not in globals() or db is None:
        return jsonify({"error": "Database is not available"}), 500
    client_ip = get_client_ip()
    ok_ip, retry_ip = check_rate_limit(f"oauth_ip:{client_ip}", 30, 600)
    if not ok_ip:
        return jsonify({"error": f"Too many login attempts. Please wait {retry_ip} seconds."}), 429

    data = request.get_json() or {}
    id_token = (data.get("idToken") or "").strip()
    if not id_token:
        return jsonify({"error": "Missing Firebase ID token."}), 400

    try:
        decoded = fb_auth.verify_id_token(id_token)
    except Exception as e:
        print(f"Błąd weryfikacji Firebase ID token: {e}")
        return jsonify({"error": "Invalid or expired authentication token."}), 401

    email = (decoded.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "This provider did not return an email address. Please allow email access or sign in with Google/email."}), 400

    firebase_uid = decoded.get("uid", "")
    full_name = (decoded.get("name") or "").strip()
    avatar_url = (decoded.get("picture") or "").strip()
    provider_id = (decoded.get("firebase", {}) or {}).get("sign_in_provider", "oauth")

    try:
        user_doc_ref = db.collection('users').document(email)
        user_snap = user_doc_ref.get()

        if not user_snap.exists:
            now_iso = datetime.utcnow().isoformat()
            init_sub = {
                'tier': 'starter',
                'status': 'free',
                'live_minutes_used': 0.0,
                'live_minutes_limit': SUBSCRIPTION_PLANS['starter']['live_minutes_limit'],
                'extra_live_minutes': 0.0,
                'billing_cycle_start': now_iso
            }
            user_doc_ref.set({
                'email': email,
                'full_name': full_name or email.split('@')[0],
                'avatar_url': avatar_url,
                'firebase_uid': firebase_uid,
                'auth_providers': [provider_id],
                'created_at': firestore.SERVER_TIMESTAMP,
                'subscription': init_sub
            })
            effective_name = full_name or email.split('@')[0]
            effective_avatar = avatar_url
        else:
            user_data = user_snap.to_dict() or {}
            updates = {'firebase_uid': firebase_uid}
            existing_providers = user_data.get('auth_providers') or []
            if provider_id not in existing_providers:
                updates['auth_providers'] = existing_providers + [provider_id]
            if full_name and not user_data.get('full_name'):
                updates['full_name'] = full_name
            if avatar_url and not user_data.get('avatar_url'):
                updates['avatar_url'] = avatar_url
            user_doc_ref.set(updates, merge=True)
            effective_name = user_data.get("full_name") or full_name or email.split('@')[0]
            effective_avatar = user_data.get("avatar_url") or user_data.get("photo_url") or user_data.get("picture") or avatar_url

        token = secrets.token_hex(32)
        db.collection('sessions').document(token).set({
            'email': email,
            'provider': provider_id,
            'created_at': firestore.SERVER_TIMESTAMP
        })

        sub = get_user_subscription(email)
        admin = is_admin(email)
        return jsonify({
            "token": token,
            "email": email,
            "full_name": effective_name,
            "avatar_url": effective_avatar,
            "is_admin": admin,
            "subscription": sub
        }), 200
    except Exception as e:
        print(f"Błąd logowania OAuth: {e}")
        return jsonify({"error": f"Server error during social sign-in: {e}"}), 500


@app.route("/api/auth/guest", methods=['POST'])
def guest_demo_login():
    """Tworzy lub wznawia bezpieczną sesję gościa (tryb podglądu: 3 czytanki, 4 filmy, 5 min Live AI na IP)."""
    if 'db' not in globals() or db is None:
        return jsonify({"error": "Database is not available"}), 500
    client_ip = get_client_ip()
    ok_ip, retry_ip = check_rate_limit(f"guest_ip:{client_ip}", 30, 600)
    if not ok_ip:
        return jsonify({"error": f"Too many demo session requests. Please wait {retry_ip} seconds."}), 429

    try:
        import hashlib
        ip_hash = hashlib.sha256(f"speakling_guest_v1:{client_ip}".encode("utf-8")).hexdigest()[:16]
        guest_email = f"guest_{ip_hash}@demo.speakling.ai"

        user_doc_ref = db.collection('users').document(guest_email)
        user_snap = user_doc_ref.get()
        if not user_snap.exists:
            now_iso = datetime.utcnow().isoformat()
            init_sub = {
                'tier': 'starter',
                'status': 'free',
                'live_minutes_used': 0.0,
                'live_minutes_limit': 5.0,
                'extra_live_minutes': 0.0,
                'billing_cycle_start': now_iso
            }
            user_doc_ref.set({
                'email': guest_email,
                'full_name': 'Gość (Tryb podglądu)',
                'is_guest': True,
                'created_at': firestore.SERVER_TIMESTAMP,
                'subscription': init_sub
            })

        token = secrets.token_hex(32)
        db.collection('sessions').document(token).set({
            'email': guest_email,
            'provider': 'guest_demo',
            'is_guest': True,
            'created_at': firestore.SERVER_TIMESTAMP
        })

        sub = get_user_subscription(guest_email)
        return jsonify({
            "token": token,
            "email": guest_email,
            "full_name": "Gość (Demo)",
            "name": "Gość (Demo)",
            "is_guest": True,
            "is_admin": False,
            "subscription": sub
        }), 200
    except Exception as e:
        print(f"Błąd tworzenia sesji gościa: {e}")
        return jsonify({"error": f"Guest demo session error: {e}"}), 500

@app.route("/api/logout", methods=['POST'])
def logout():
    if 'db' not in globals() or db is None:
        return jsonify({"error": "Baza danych nie jest dostępna"}), 500
    token = _extract_session_token_from_headers()
    if token:
        SESSION_TOKEN_CACHE.pop(token, None)
        try:
            db.collection('sessions').document(token).delete()
        except Exception as e:
            print(f"Błąd podczas wylogowywania: {e}")
    return jsonify({"message": "Wylogowano pomyślnie"}), 200

# --- KONFIGURACJA EMAIL (ZMIENNE ŚRODOWISKOWE) ---
EMAIL_HOST = os.getenv("EMAIL_HOST")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", 587))
EMAIL_USERNAME = os.getenv("EMAIL_USERNAME")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD")

# Sprawdzanie, czy zmienne email są załadowane
if not all([EMAIL_HOST, EMAIL_USERNAME, EMAIL_PASSWORD]):
    print("OSTRZEŻENIE: Brak pełnej konfiguracji EMAIL w .env. Funkcja wysyłania e-maili może nie działać.")
    # Możesz tu np. wyłączyć endpoint wysyłania e-maili, jeśli wolisz.


API_TOKEN = API_TOKEN
API_URL = API_URL
headers = {
    "Authorization": f"Bearer {API_TOKEN}",
    "Content-Type": "application/json"
}

PREDEFINED_TOPICS = [
    "Technology", "Future", "Science", "History", "Fantasy", "Mystery",
    "Adventure", "Discovery", "Innovation", "Nature", "Space", "AI",
    "Biography", "Business", "Psychology", "Art", "Music", "Travel"
]

# --- FAST IN-MEMORY CACHES FOR COST & SPEED OPTIMIZATION ---
TRANSLATION_CACHE = {}
SENTENCE_TRANSLATION_CACHE = {}
EXPLAIN_WORD_CACHE = {}
BASE_FORM_CACHE = {}
_GEMINI_HTTP_SESSION = requests.Session()


def fast_translate_llm(prompt_text, max_output_tokens=220):
    """Szybkie wywołanie Gemini REST API z Keep-Alive, JSON mode i wyłączonym 'thinking' (0 budżetu myślenia),
    aby tłumaczenie pojedynczych słów/zdań trwało ~0.3-0.5s zamiast 2-4s."""
    gemini_key = GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
    if gemini_key:
        user_email = None
        try:
            user_email = get_user_from_request()
        except Exception:
            pass
        user_email = user_email or "guest@speakling.ai"

        for g_model in ("gemini-flash-lite-latest",):
            try:
                gen_cfg = {
                    "temperature": 0.1,
                    "maxOutputTokens": max_output_tokens,
                    "responseMimeType": "application/json"
                }
                payload = {
                    "contents": [{"parts": [{"text": prompt_text}]}],
                    "generationConfig": gen_cfg
                }
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{g_model}:generateContent?key={gemini_key}"
                res = _GEMINI_HTTP_SESSION.post(url, json=payload, timeout=8)
                if not res.ok:
                    continue
                data = res.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    continue
                parts = (candidates[0].get("content") or {}).get("parts") or []
                text_out = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if text_out:
                    usage = data.get("usageMetadata") or {}
                    log_api_usage(
                        user_email=user_email,
                        service="gemini",
                        feature="fast_translate",
                        model=g_model,
                        prompt_tokens=usage.get("promptTokenCount", 0) or 0,
                        completion_tokens=usage.get("candidatesTokenCount", 0) or 0
                    )
                    return text_out
            except Exception as e_fast:
                print(f"fast_translate_llm ({g_model}) fallback: {e_fast}", flush=True)

    output_data = query_deepseek(prompt_text, max_tokens=max_output_tokens)
    return output_data['choices'][0]['message']['content'].strip()

def query_deepseek(prompt_text, max_tokens=2500, model_tier="cheap"):
    user_email = None
    try:
        user_email = get_user_from_request()
    except Exception:
        pass
    if not user_email:
        user_email = "guest@speakling.ai"

    # Jeśli żaden klucz nie jest skonfigurowany
    if not OPENAI_API_KEY and not DEEPSEEK_API_KEY and not GEMINI_API_KEY:
        mock_content = generate_mock_ai_content(prompt_text)
        return {
            "choices": [{"message": {"content": mock_content}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        }

    try:
        kwargs = {}
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        res = track_chat_completion(
            user_email=user_email,
            feature="query_deepseek",
            messages=[{"role": "user", "content": prompt_text}],
            model_tier=model_tier,
            **kwargs
        )
        usage = getattr(res, 'usage', None)
        return {
            "choices": [
                {
                    "message": {
                        "content": res.choices[0].message.content or ""
                    }
                }
            ],
            "usage": {
                "prompt_tokens": getattr(usage, 'prompt_tokens', 0) if usage else 0,
                "completion_tokens": getattr(usage, 'completion_tokens', 0) if usage else 0,
                "total_tokens": getattr(usage, 'total_tokens', 0) if usage else 0
            }
        }
    except Exception as e:
        print(f"Błąd AI w query_deepseek: {e}", flush=True)
        if not OPENAI_API_KEY and not DEEPSEEK_API_KEY and not GEMINI_API_KEY:
            mock_content = generate_mock_ai_content(prompt_text)
            return {
                "choices": [{"message": {"content": mock_content}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            }
        raise


def query_deepseek_with_system(system_prompt, user_prompt, max_tokens=2500, model_tier="cheap"):
    user_email = None
    try:
        user_email = get_user_from_request()
    except Exception:
        pass
    if not user_email:
        user_email = "guest@speakling.ai"

    if not OPENAI_API_KEY and not DEEPSEEK_API_KEY and not GEMINI_API_KEY:
        mock_content = generate_mock_ai_content(user_prompt, system_prompt)
        return {
            "choices": [{"message": {"content": mock_content}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        }

    try:
        kwargs = {}
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        res = track_chat_completion(
            user_email=user_email,
            feature="query_deepseek_with_system",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            model_tier=model_tier,
            **kwargs
        )
        usage = getattr(res, 'usage', None)
        return {
            "choices": [
                {
                    "message": {
                        "content": res.choices[0].message.content or ""
                    }
                }
            ],
            "usage": {
                "prompt_tokens": getattr(usage, 'prompt_tokens', 0) if usage else 0,
                "completion_tokens": getattr(usage, 'completion_tokens', 0) if usage else 0,
                "total_tokens": getattr(usage, 'total_tokens', 0) if usage else 0
            }
        }
    except Exception as e:
        print(f"Błąd AI w query_deepseek_with_system: {e}", flush=True)
        if not OPENAI_API_KEY and not DEEPSEEK_API_KEY and not GEMINI_API_KEY:
            mock_content = generate_mock_ai_content(user_prompt, system_prompt)
            return {
                "choices": [{"message": {"content": mock_content}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            }
        raise

@app.route("/api/get-topics", methods=['GET'])
def get_topics():
    sampled_topics = random.sample(PREDEFINED_TOPICS, 5)
    return jsonify(sampled_topics)

SYNTAX_DETECTION_RULES = [
    {
        "id": "inversion_nor_neither",
        "regex": re.compile(r"\b(nor|neither)\s+(did|do|does|was|were|is|are|am|had|have|has|can|could|will|would|shall|should|may|might|must)\s+(i|you|he|she|it|we|they|there|one|anyone|anybody|someone|somebody|everyone|everybody|nobody|this|that|these|those|the\s+[a-z]+|his\s+[a-z]+|her\s+[a-z]+|their\s+[a-z]+|our\s+[a-z]+|my\s+[a-z]+|[a-z]+)(?:\s+([a-z]+(?:\s+[a-z]+)?))?", re.IGNORECASE),
        "type": "Składnia · Inwersja po 'nor / neither'",
        "pattern_fn": lambda m: f"{m.group(1).lower()} + [operator: {m.group(2).lower()}] + [osoba] + [czasownik]",
        "translation": "ani też (ktoś) nie... / i również nie...",
        "explanation": "Po słowach przeczących „nor” oraz „neither” stosujemy inwersję (szyk jak w pytaniu): operator (np. did, was, can, have) stawiamy PRZED osobą, a główny czasownik zostaje w formie podstawowej (bez dodatkowego „not”).",
        "example": "He didn't apologize, nor did he explain why. — Nie przeprosił, ani też nie wyjaśnił dlaczego."
    },
    {
        "id": "inversion_not_only",
        "regex": re.compile(r"\b(not\s+only)\s+(did|do|does|was|were|is|are|am|had|have|has|can|could|will|would|shall|should|may|might|must)\s+(i|you|he|she|it|we|they|there|this|that|the\s+[a-z]+|[a-z]+)(?:\s+([a-z]+))?", re.IGNORECASE),
        "type": "Składnia · Inwersja emfatyczna",
        "pattern_fn": lambda m: f"Not only + [operator: {m.group(2).lower()}] + [osoba] + [czasownik]..., (but also...)",
        "translation": "nie tylko..., ale również... (z mocnym akcentem)",
        "explanation": "Gdy zdanie lub człon zaczyna się od „Not only”, w pierwszej części stosujemy szyk pytający (inwersję) — operator stawiamy przed osobą, aby podkreślić wagę wypowiedzi.",
        "example": "Not only did she finish early, but she also helped others. — Nie dość, że skończyła wcześniej, to jeszcze pomogła innym."
    },
    {
        "id": "inversion_little_did",
        "regex": re.compile(r"\b(little)\s+(did|do|does|had|would|could)\s+(i|you|he|she|it|we|they|anyone|the\s+[a-z]+|[a-z]+)\s+(know|realize|realise|think|suspect|imagine|expect|dream|guess)", re.IGNORECASE),
        "type": "Składnia · Inwersja z 'Little'",
        "pattern_fn": lambda m: f"Little {m.group(2).lower()} + [osoba] + {m.group(4).lower()}...",
        "translation": "nawet nie przypuszczał(a) / nie miał(a) pojęcia, że...",
        "explanation": "Konstrukcja „Little did [ktoś] know / realize” oznacza, że ktoś zupełnie nie zdawał sobie sprawy z tego, co nastąpi. Po „Little” na początku zdania obowiązuje szyk pytający.",
        "example": "Little did he know what awaited him. — Nie miał pojęcia, co go czeka."
    },
    {
        "id": "inversion_no_sooner",
        "regex": re.compile(r"\b(no\s+sooner)\s+(had|did)\s+(i|you|he|she|it|we|they|the\s+[a-z]+|[a-z]+)\s+([a-z]+)(?:[^.!?]*?\b(than)\b)?", re.IGNORECASE),
        "type": "Składnia · Inwersja czasowa",
        "pattern_fn": lambda m: "No sooner + had + [osoba] + [III forma czasownika] ... than ...",
        "translation": "ledwie co..., gdy...",
        "explanation": "Wyrażenie „No sooner... than...” opisuje czynność, po której natychmiast wydarzyła się kolejna. Wymaga szyku pytającego (zazwyczaj „had” przed osobą) oraz spójnika „than”.",
        "example": "No sooner had he sat down than the phone rang. — Ledwie usiadł, gdy zadzwonił telefon."
    },
    {
        "id": "inversion_hardly_scarcely",
        "regex": re.compile(r"\b(hardly|scarcely|barely)\s+(had|did)\s+(i|you|he|she|it|we|they|the\s+[a-z]+|[a-z]+)\s+([a-z]+)(?:[^.!?]*?\b(when|before)\b)?", re.IGNORECASE),
        "type": "Składnia · Inwersja czasowa",
        "pattern_fn": lambda m: f"{m.group(1).capitalize()} + had + [osoba] + [III forma] ... when ...",
        "translation": "zaledwie / ledwo co..., kiedy...",
        "explanation": "Konstrukcja „Hardly / Scarcely had... when...” podkreśla, że jedno zdarzenie nastąpiło ułamek sekundy po drugim. Po przysłówku na początku zdania operator „had” stawiamy przed osobą.",
        "example": "Hardly had I closed my eyes when the alarm went off. — Ledwie zamknąłem oczy, kiedy zadzwonił budzik."
    },
    {
        "id": "inversion_negative_adverbs",
        "regex": re.compile(r"\b(never|seldom|rarely|under\s+no\s+circumstances|on\s+no\s+account|in\s+no\s+way)\s+(did|do|does|was|were|is|are|am|had|have|has|can|could|will|would|shall|should)\s+(i|you|he|she|it|we|they|there|the\s+[a-z]+|[a-z]+)\s+([a-z]+)", re.IGNORECASE),
        "type": "Składnia · Inwersja po przysłówku przeczącym",
        "pattern_fn": lambda m: f"{m.group(1).capitalize()} + [operator: {m.group(2).lower()}] + [osoba] + [czasownik]",
        "translation": "nigdy / rzadko kiedy / pod żadnym pozorem...",
        "explanation": "Postawienie słów takich jak „Never”, „Rarely”, „Seldom” na początku zdania wymaga inwersji (operator przed osobą), co nadaje zdaniu wyrazisty, literacki lub perswazyjny ton.",
        "example": "Never have I seen such determination. — Nigdy w życiu nie widziałem takiej determinacji."
    },
    {
        "id": "inversion_only_not_until",
        "regex": re.compile(r"\b(only\s+then|only\s+later|only\s+recently|only\s+by\s+[a-z]+ing|not\s+until\s+[^,]+)\s+(did|do|does|was|were|had|have|can|could|will|would)\s+(i|you|he|she|it|we|they|the\s+[a-z]+|[a-z]+)\s+([a-z]+)", re.IGNORECASE),
        "type": "Składnia · Inwersja po 'Only / Not until'",
        "pattern_fn": lambda m: f"Only [...] / Not until [...] + [{m.group(2).lower()}] + [osoba] + [czasownik]",
        "translation": "dopiero wtedy / dopiero gdy...",
        "explanation": "Gdy zdanie rozpoczyna się od „Only then”, „Only after...”, „Only by...” lub „Not until...”, w głównej części zdania stosujemy szyk pytający (operator przed podmiotem).",
        "example": "Only then did I understand what she meant. — Dopiero wtedy zrozumiałem, co miała na myśli."
    },
    {
        "id": "conditional_inversion_had",
        "regex": re.compile(r"(?:^|[,;]\s*)\b(had)\s+(it\s+not\s+been\s+for|(?:i|you|he|she|it|we|they)\s+(?:not\s+)?(?:known|seen|been|done|gone|had|taken|made|come|left|stayed|listened|realized|thought|asked|told|arrived|[a-z]+ed))\b", re.IGNORECASE),
        "type": "Składnia · Inwersja warunkowa (bez 'if')",
        "pattern_fn": lambda m: "Had + [osoba] + [III forma czasownika]... (zamiast: If + osoba + had...)",
        "translation": "gdyby (ktoś)... / gdyby nie...",
        "explanation": "W eleganckim języku angielskim w III okresie warunkowym można pominąć „if”, przenosząc „Had” na początek zdania przed osobę.",
        "example": "Had I known earlier, I would have helped you. — Gdybym wiedział wcześniej, pomógłbym ci."
    },
    {
        "id": "double_comparative",
        "regex": re.compile(r"\b(the\s+(?:more|less|fewer|better|worse|harder|faster|longer|sooner|higher|lower|older|closer|[a-z]+er)\b[^,;.!?]{1,45},\s*the\s+(?:more|less|fewer|better|worse|harder|faster|longer|sooner|higher|lower|older|closer|[a-z]+er))\b", re.IGNORECASE),
        "type": "Składnia · Podwójny stopień wyższy",
        "pattern_fn": lambda m: "The + [stopień wyższy], the + [stopień wyższy]",
        "translation": "im bardziej..., tym bardziej...",
        "explanation": "Konstrukcja „The more..., the more...” wyraża zależność przyczynowo-skutkową: im bardziej zmienia się jedna rzecz, tym bardziej zmienia się druga.",
        "example": "The more you practice, the easier it gets. — Im więcej ćwiczysz, tym staje się to łatwiejsze."
    },
    {
        "id": "as_if_past_subjunctive",
        "regex": re.compile(r"\b(as\s+if|as\s+though)\s+(i|you|he|she|it|we|they|the\s+[a-z]+|[a-z]+)\s+(could|would|were|had|knew|owned|wanted|needed|felt|understood|did|didn't|[a-z]+ed)\b", re.IGNORECASE),
        "type": "Składnia · Porównanie hipotetyczne (as if / as though)",
        "pattern_fn": lambda m: f"{m.group(1).lower()} + [osoba] + [czas przeszły: {m.group(3).lower()}]",
        "translation": "tak, jakby... (hipoteza / wyobrażenie)",
        "explanation": "Po zwrotach „as if” oraz „as though” używamy czasu przeszłego (Past Simple / could / were), aby zaznaczyć, że sytuacja jest tylko porównaniem lub hipotezą, a nie dosłownym faktem.",
        "example": "It was as if the AI could read his thoughts. — To było tak, jakby AI potrafiło czytać w jego myślach."
    },
    {
        "id": "would_rather_had_better",
        "regex": re.compile(r"\b((?:would|'d)\s+rather\s+(?:not\s+)?[a-z]+(?:\s+[^.!?]*?\bthan\s+[a-z]+)?|(?:had|'d)\s+better\s+(?:not\s+)?[a-z]+)\b", re.IGNORECASE),
        "type": "Składnia · Konstrukcja 'would rather / had better'",
        "pattern_fn": lambda m: "would rather + [czasownik podstawowy] (+ than...) / had better + [czasownik podstawowy]",
        "translation": "wolałby(m) raczej... / lepiej żeby(ś)...",
        "explanation": "Po wyrażeniach „would rather” (woleć) oraz „had better” (lepiej coś zrobić) czasownik główny występuje zawsze w czystej formie podstawowej (bez „to”).",
        "example": "I would rather ask a question than stay quiet. — Wolałbym zadać pytanie niż milczeć."
    },
    {
        "id": "high_time_past",
        "regex": re.compile(r"\b(it(?:'s|\s+is|\s+was)\s+(?:high\s+|about\s+)?time)\s+(i|you|he|she|it|we|they|the\s+[a-z]+|[a-z]+)\s+([a-z]+ed|went|left|started|took|made|got|found|knew|told|spoke|did|came|began)\b", re.IGNORECASE),
        "type": "Składnia · Konstrukcja 'It's high time'",
        "pattern_fn": lambda m: "It's (high / about) time + [osoba] + [czasownik w Past Simple]",
        "translation": "najwyższy czas, żeby (ktoś coś zrobił)",
        "explanation": "Mimo że mówimy o teraźniejszości lub przyszłości, po zwrocie „It's high time” + osoba stawiamy czasownik w czasie przeszłym (Past Simple).",
        "example": "It's high time we went home. — Najwyższy czas, żebyśmy poszli do domu."
    },
    {
        "id": "instead_of_rather_than_gerund",
        "regex": re.compile(r"\b((?:instead\s+of|rather\s+than)\s+[a-z]+ing(?:\s+[a-z]+)?)\b", re.IGNORECASE),
        "type": "Składnia · Przyimek + forma -ing (Gerund)",
        "pattern_fn": lambda m: "instead of / rather than + [czasownik z końcówką -ing]",
        "translation": "zamiast (robić coś)...",
        "explanation": "Po wyrażeniach „instead of” oraz „rather than” czasownik przyjmuje formę z końcówką -ing (tzw. Gerund), odpowiadającą polskiemu bezokolicznikowi po słowie „zamiast”.",
        "example": "Instead of apologising, she asked a question. — Zamiast przepraszać, zadała pytanie."
    },
    {
        "id": "used_to_habit",
        "regex": re.compile(r"\b((?:(?:am|is|are|was|were|get|got|getting|become|became)\s+used\s+to\s+[a-z]+ing)|(?:used\s+to\s+(?:be|have|do|go|live|work|play|think|say|make|take|see|come|know|get|feel|[a-z]+)))\b", re.IGNORECASE),
        "type": "Składnia · Konstrukcja 'used to / be used to'",
        "pattern_fn": lambda m: "be/get used to + [czasownik -ing] (przywyknąć) LUB used to + [bezokolicznik] (zwykło się dawniej)",
        "translation": "być przyzwyczajonym do... / mieć w zwyczaju (kiedyś)...",
        "explanation": "„Used to + bezokolicznik” opisuje dawne nawyki z przeszłości (już nieaktualne), natomiast „be/get used to + -ing” oznacza bycie przyzwyczajonym lub przyzwyczajanie się do czegoś.",
        "example": "I used to live here, so I am used to waking up early. — Kiedyś tu mieszkałem, więc jestem przyzwyczajony do wczesnego wstawania."
    },
    {
        "id": "so_such_that_result",
        "regex": re.compile(r"\b((?:so\s+[a-z]+(?:\s+[a-z]+)?|such\s+(?:a|an)?\s*[a-z]+\s+[a-z]+)\s+that\s+(?:i|you|he|she|it|we|they|there|[a-z]+))\b", re.IGNORECASE),
        "type": "Składnia · Konstrukcja skutkowa 'so / such ... that'",
        "pattern_fn": lambda m: "so + [przymiotnik/przysłówek] + that... / such + (a/an) + [przymiotnik + rzeczownik] + that...",
        "translation": "tak (bardzo)..., że...",
        "explanation": "„So” łączymy z samym przymiotnikiem lub przysłówkiem (np. so fast that...), a „such” z rzeczownikiem (np. such a good book that...), aby wyrazić skutek.",
        "example": "It was so cold that the lake froze. — Było tak zimno, że jezioro zamarzło."
    }
]


def detect_sentence_syntax(sentence, clicked_word=""):
    if not sentence or not isinstance(sentence, str):
        return None
    clean_sentence = sentence.strip()
    if not clean_sentence:
        return None
    lower_word = re.sub(r"[^a-zA-Z'-]", "", clicked_word or "").lower()
    matches = []
    for rule in SYNTAX_DETECTION_RULES:
        m = rule["regex"].search(clean_sentence)
        if m:
            matched_phrase = m.group(0).strip().rstrip(".,!?;:")
            pattern_str = rule["pattern_fn"](m)
            words_in_phrase = [w for w in re.split(r"[^a-z'-]+", matched_phrase.lower()) if w]
            is_clicked_part = bool(lower_word and lower_word in words_in_phrase)
            matches.append({
                "id": rule["id"],
                "chunk": matched_phrase,
                "type": rule["type"],
                "pattern": pattern_str,
                "translation": rule["translation"],
                "explanation": rule["explanation"],
                "example": rule["example"],
                "is_clicked_word_part": is_clicked_part
            })
    if not matches:
        return None
    for item in matches:
        if item["is_clicked_word_part"]:
            return item
    return matches[0]


@app.route("/api/translate", methods=['POST'])
def translate_text():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    text_to_translate = (data.get("text") or "")[:5000]
    context_sentence = (data.get("context") or "")[:5000] if data.get("context") else None
    source_lang = data.get("source_lang", "English").strip() or "English"
    target_lang = data.get("target_lang", "Polish").strip() or "Polish"
    if not text_to_translate:
        return jsonify({"error": "Brak tekstu do tłumaczenia"}), 400

    # 1. Sprawdź pamięć podręczną (0 tokenów, 0 kosztu, odpowiedź natychmiastowa)
    cache_key = f"v2__{text_to_translate.strip().lower()}__#__{source_lang.lower()}__#__{target_lang.lower()}__#__{context_sentence.strip().lower() if context_sentence else ''}"
    if cache_key in TRANSLATION_CACHE:
        cached = TRANSLATION_CACHE[cache_key]
        if isinstance(cached, dict):
            return jsonify(cached)
        return jsonify({"translation": cached, "sentence_translation": ""})

    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    words_list = text_to_translate.strip().split()
    is_phrase = len(words_list) > 1
    is_full_sentence_no_ctx = len(words_list) > 5 and not (context_sentence and context_sentence.strip() and context_sentence.strip().lower() != text_to_translate.strip().lower())
    has_context = bool(context_sentence and context_sentence.strip() and context_sentence.strip().lower() != text_to_translate.strip().lower())
    rule_syntax = detect_sentence_syntax(context_sentence if has_context else text_to_translate, text_to_translate)

    sent_cache_key = f"{(context_sentence if has_context else text_to_translate).strip().lower()}__{source_lang.lower()}__{target_lang.lower()}"
    cached_sentence_trans = SENTENCE_TRANSLATION_CACHE.get(sent_cache_key, "")

    # Szybka ścieżka: pełne zdanie bez osobnego kontekstu (np. pauza w Media Buddy lub Tłumacz Błyskawiczny), które jest już w cache zdań
    if is_full_sentence_no_ctx and cached_sentence_trans:
        fast_result = {
            "translation": cached_sentence_trans,
            "sentence_translation": "",
            "detected_chunk": rule_syntax["chunk"] if rule_syntax else None,
            "chunk_translation": rule_syntax["translation"] if rule_syntax else None,
            "chunk_type": rule_syntax["type"] if rule_syntax else None,
            "syntax_chunk": rule_syntax["chunk"] if rule_syntax else None,
            "syntax_pattern": rule_syntax["pattern"] if rule_syntax else None,
            "syntax_explanation": rule_syntax["explanation"] if rule_syntax else None,
            "syntax_example": rule_syntax["example"] if rule_syntax else None,
            "detected_syntax": rule_syntax
        }
        TRANSLATION_CACHE[cache_key] = fast_result
        return jsonify(fast_result)

    if has_context:
        sent_field_instr = (
            "" if cached_sentence_trans else f',\n  "sentence_translation": "natural {target_lang} translation of the sentence"'
        )
        if is_phrase:
            translation_prompt = (
                f"Translate {source_lang} phrase '{text_to_translate}' in sentence: \"{context_sentence}\" into {target_lang}.\n"
                f"Return ONLY raw JSON:\n"
                f"{{\n"
                f'  "detected_chunk": "{text_to_translate}",\n'
                f'  "chunk_translation": "contextual {target_lang} translation",\n'
                f'  "chunk_type": "Zwrot / Kolokacja" or "Składnia / Inwersja",\n'
                f'  "translation": "{target_lang} translation + 1-2 synonyms"{sent_field_instr}\n'
                f"}}"
            )
        else:
            translation_prompt = (
                f"User clicked word '{text_to_translate}' in {source_lang} sentence: \"{context_sentence}\".\n"
                f"If '{text_to_translate}' forms a phrasal verb, collocation, idiom, or inversion/syntax structure with neighboring words in this sentence, put that multi-word phrase in detected_chunk (otherwise null).\n"
                f"Return ONLY raw JSON in {target_lang}:\n"
                f"{{\n"
                f'  "detected_chunk": "multi-word chunk from sentence or null",\n'
                f'  "chunk_translation": "{target_lang} translation of chunk or null",\n'
                f'  "chunk_type": "Phrasal verb" or "Kolokacja" or "Idiom" or "Składnia / Inwersja" or null,\n'
                f'  "translation": "contextual {target_lang} meaning of \'{text_to_translate}\' + 2 synonyms"{sent_field_instr}\n'
                f"}}"
            )
    else:
        if is_full_sentence_no_ctx:
            translation_prompt = (
                f"Translate this {source_lang} text into natural {target_lang}:\n"
                f"\"{text_to_translate}\"\n"
                f"Return ONLY raw JSON: {{\"translation\": \"...\"}}"
            )
        elif is_phrase:
            translation_prompt = (
                f"Translate {source_lang} phrase \"{text_to_translate}\" into {target_lang}.\n"
                f"Return ONLY raw JSON: {{\"translation\": \"natural {target_lang} translation + 1-2 synonyms\", \"chunk_type\": \"Zwrot / Kolokacja\"}}"
            )
        else:
            translation_prompt = (
                f"Translate {source_lang} word '{text_to_translate}' into {target_lang} (main meaning + 2-3 common synonyms separated by commas).\n"
                f"Return ONLY raw JSON: {{\"translation\": \"...\"}}"
            )

    try:
        raw_text = fast_translate_llm(translation_prompt, max_output_tokens=180)
        print(f"RAW TRANSLATION RESPONSE: {repr(raw_text)}", flush=True)

        parsed_json = None
        clean_text = raw_text
        if clean_text.startswith("```"):
            clean_text = re.sub(r'^```(?:json)?\s*', '', clean_text)
            clean_text = re.sub(r'\s*```$', '', clean_text).strip()

        json_match = re.search(r'\{.*\}', clean_text, re.DOTALL)
        if json_match:
            try:
                parsed_json = json.loads(json_match.group(0))
            except Exception:
                pass

        syntax_chunk = None
        syntax_pattern = None
        syntax_explanation = None
        syntax_example = None

        if parsed_json and isinstance(parsed_json, dict):
            word_translation = str(parsed_json.get("translation") or "").strip()
            sentence_translation = str(parsed_json.get("sentence_translation") or cached_sentence_trans or "").strip()
            detected_chunk = parsed_json.get("detected_chunk")
            if detected_chunk and str(detected_chunk).strip().lower() not in ("null", "none", ""):
                detected_chunk = str(detected_chunk).strip()
                if not is_phrase and detected_chunk.lower() == text_to_translate.strip().lower():
                    detected_chunk = None
            else:
                detected_chunk = text_to_translate if (is_phrase and not is_full_sentence_no_ctx) else None
            chunk_translation = str(parsed_json.get("chunk_translation") or (word_translation if detected_chunk else "") or "").strip() if detected_chunk else None
            chunk_type = str(parsed_json.get("chunk_type") or ("Fraza" if detected_chunk else "") or "").strip() if detected_chunk else None

            raw_sc = parsed_json.get("syntax_chunk")
            raw_sp = parsed_json.get("syntax_pattern")
            raw_se = parsed_json.get("syntax_explanation")
            raw_sex = parsed_json.get("syntax_example")
            if raw_sc and str(raw_sc).strip().lower() not in ("null", "none", ""):
                syntax_chunk = str(raw_sc).strip()
            if raw_sp and str(raw_sp).strip().lower() not in ("null", "none", ""):
                syntax_pattern = str(raw_sp).strip()
            if raw_se and str(raw_se).strip().lower() not in ("null", "none", ""):
                syntax_explanation = str(raw_se).strip()
            if raw_sex and str(raw_sex).strip().lower() not in ("null", "none", ""):
                syntax_example = str(raw_sex).strip()
        else:
            lines = [l.strip() for l in raw_text.split('\n') if l.strip()]
            cleaned_lines = []
            for l in lines:
                l = re.sub(r'^(?:line \d+:|translation:|polish:|english:|\d+[\.\)\-:])\s*', '', l, flags=re.IGNORECASE)
                l = l.strip('\'" \t\n\r.?!')
                if l:
                    cleaned_lines.append(l)
            word_translation = cleaned_lines[0] if cleaned_lines else raw_text
            sentence_translation = (cleaned_lines[1] if (has_context and len(cleaned_lines) > 1) else "") or cached_sentence_trans
            detected_chunk = text_to_translate if (is_phrase and not is_full_sentence_no_ctx) else None
            chunk_translation = word_translation if detected_chunk else None
            chunk_type = "Fraza" if detected_chunk else None

        if has_context and sentence_translation:
            if len(SENTENCE_TRANSLATION_CACHE) > 5000:
                SENTENCE_TRANSLATION_CACHE.clear()
            SENTENCE_TRANSLATION_CACHE[sent_cache_key] = sentence_translation
        elif is_full_sentence_no_ctx and word_translation:
            if len(SENTENCE_TRANSLATION_CACHE) > 5000:
                SENTENCE_TRANSLATION_CACHE.clear()
            SENTENCE_TRANSLATION_CACHE[sent_cache_key] = word_translation

        # Merge with deterministic rule_syntax if available
        detected_syntax = None
        if rule_syntax:
            syntax_chunk = syntax_chunk or rule_syntax["chunk"]
            syntax_pattern = syntax_pattern or rule_syntax["pattern"]
            syntax_explanation = syntax_explanation or rule_syntax["explanation"]
            syntax_example = syntax_example or rule_syntax["example"]
            syntax_trans = chunk_translation if (detected_chunk and detected_chunk.lower() == rule_syntax["chunk"].lower()) else rule_syntax["translation"]
            detected_syntax = {
                "chunk": syntax_chunk,
                "type": rule_syntax["type"],
                "pattern": syntax_pattern,
                "translation": syntax_trans,
                "explanation": syntax_explanation,
                "example": rule_syntax["example"],
                "is_clicked_word_part": rule_syntax["is_clicked_word_part"]
            }
            if not detected_chunk and rule_syntax["is_clicked_word_part"]:
                detected_chunk = rule_syntax["chunk"]
                chunk_translation = rule_syntax["translation"]
                chunk_type = rule_syntax["type"]
        elif syntax_pattern or syntax_explanation or (chunk_type and ("składnia" in chunk_type.lower() or "inwersja" in chunk_type.lower())):
            target_sc = syntax_chunk or detected_chunk or text_to_translate
            detected_syntax = {
                "chunk": target_sc,
                "type": chunk_type if (chunk_type and ("składnia" in chunk_type.lower() or "inwersja" in chunk_type.lower() or "konstrukcja" in chunk_type.lower())) else "Składnia · Konstrukcja zdaniowa",
                "pattern": syntax_pattern or target_sc,
                "translation": chunk_translation or word_translation,
                "explanation": syntax_explanation or "Konstrukcja składniowa wymagająca określonego szyku wyrazów w zdaniu.",
                "example": syntax_example or "",
                "is_clicked_word_part": True
            }
            if not detected_chunk and syntax_chunk:
                detected_chunk = syntax_chunk
                chunk_translation = chunk_translation or word_translation
                chunk_type = detected_syntax["type"]

        result = {
            "translation": word_translation,
            "sentence_translation": sentence_translation,
            "detected_chunk": detected_chunk,
            "chunk_translation": chunk_translation,
            "chunk_type": chunk_type,
            "syntax_chunk": detected_syntax["chunk"] if detected_syntax else None,
            "syntax_pattern": detected_syntax["pattern"] if detected_syntax else None,
            "syntax_explanation": detected_syntax["explanation"] if detected_syntax else None,
            "syntax_example": detected_syntax["example"] if detected_syntax else None,
            "detected_syntax": detected_syntax
        }

        # Zapisz w pamięci podręcznej (zabezpieczenie limitu rozmiaru)
        if len(TRANSLATION_CACHE) > 5000:
            TRANSLATION_CACHE.clear()
        TRANSLATION_CACHE[cache_key] = result

        return jsonify(result)
    except (KeyError, IndexError) as e:
        return jsonify({"error": "Nie udało się przetłumaczyć tekstu", "details": str(e)}), 500
    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Błąd połączenia z API: {str(e)}"}), 500
    except Exception as e:
        return jsonify({"error": f"Błąd podczas tłumaczenia: {str(e)}"}), 500

@app.route("/api/translate/ai-assistant", methods=['POST'])
def translate_ai_assistant():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    data = request.get_json() or {}
    text = (data.get("text") or "").strip()[:2000]
    translation = (data.get("translation") or "").strip()[:2000]
    source_lang = data.get("source_lang", "English").strip() or "English"
    target_lang = data.get("target_lang", "Polish").strip() or "Polish"
    question = (data.get("question") or "").strip()[:600]

    if not text:
        return jsonify({"error": "Brak tekstu źródłowego"}), 400

    if question:
        prompt = (
            f"You are an expert AI Language Assistant in Speakling.\n"
            f"Source text ({source_lang}): \"{text}\"\n"
            f"Translation ({target_lang}): \"{translation}\"\n"
            f"User Question: \"{question}\"\n\n"
            f"Answer the user's question directly, concisely (max 3 sentences) in English with clear examples and linguistic context."
        )
    else:
        prompt = (
            f"You are an expert AI Language Assistant in Speakling.\n"
            f"Source text ({source_lang}): \"{text}\"\n"
            f"Translation ({target_lang}): \"{translation}\"\n\n"
            f"Provide an insightful, concise context breakdown (max 2 sentences) explaining the nuance, idiomatic meaning, or grammar point of this translation in context."
        )

    try:
        output_data = query_deepseek(prompt, max_tokens=200)
        content = output_data['choices'][0]['message']['content'].strip()
        return jsonify({"explanation": content})
    except Exception as e:
        print(f"Error in translate_ai_assistant: {e}", flush=True)
        return jsonify({"explanation": f"Translations depend on context. Here, '{text}' naturally corresponds to '{translation}' in {target_lang}."})


@app.route("/api/explain-word", methods=['POST'])
def explain_word():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    text_to_explain = data.get("text")
    context_sentence = data.get("context", "")
    if not text_to_explain:
        return jsonify({"error": "Brak tekstu do wyjaśnienia"}), 400

    # 1. Sprawdź pamięć podręczną (0 tokenów, 0 kosztu)
    cache_key = f"{text_to_explain.strip().lower()}__#__{context_sentence.strip().lower() if context_sentence else ''}"
    if cache_key in EXPLAIN_WORD_CACHE:
        return jsonify(EXPLAIN_WORD_CACHE[cache_key])

    explain_prompt = (
        f"Provide a detailed dictionary entry for the English word or phrase '{text_to_explain}'.\n"
        f"You must respond ONLY with a JSON object. Do not include any markdown styling like ```json or any other text before or after the JSON structure. Respond ONLY with valid JSON.\n\n"
        f"The JSON structure must match this example EXACTLY:\n"
        f"{{\n"
        f"  \"word\": \"{text_to_explain}\",\n"
        f"  \"phonetic\": \"/IPA_pronunciation/\",\n"
        f"  \"direct_translations\": [\"tłumaczenie1\", \"tłumaczenie2\"],\n"
        f"  \"inflections\": \"Odmiany tego słowa po polsku (dla czasowników: wypisz wszelkie formy np. go - went, gone, going, goes; dla przymiotników stopnie: np. tall - taller, tallest; dla rzeczowników nieregularna liczba mnoga: np. child - children. Jeśli słowo/fraza nie odmienia się, wstaw null)\",\n"
        f"  \"meanings\": [\n"
        f"    {{\n"
        f"      \"partOfSpeech\": \"noun\",\n"
        f"      \"definition_en\": \"English explanation\",\n"
        f"      \"definition_pl\": \"Polish explanation\",\n"
        f"      \"examples\": [\n"
        f"        {{\n"
        f"          \"en\": \"Example sentence in English.\",\n"
        f"          \"pl\": \"Tłumaczenie przykładowego zdania na polski.\"\n"
        f"        }}\n"
        f"      ]\n"
        f"    }}\n"
        f"  ]\n"
        f"}}\n\n"
        f"Ensure that direct_translations contains 2-4 direct, concise, single-word (or very short) translations in Polish.\n"
        f"If the text is a phrase (multiple words) and does not have a single partOfSpeech or phonetic transcription, you can set phonetic to \"\", and partOfSpeech to \"phrase\".\n"
        f"Make sure to provide at least 1-2 meanings, and at least 1-2 high-quality example sentences for each meaning."
    )

    try:
        output_data = query_deepseek(explain_prompt, max_tokens=None)
        content = output_data['choices'][0]['message']['content'].strip()

        # Clean markdown code blocks if present
        if content.startswith('```json'):
            content = content[7:]
        elif content.startswith('```'):
            content = content[3:]
        if content.endswith('```'):
            content = content[:-3]
        content = content.strip()

        parsed_json = json.loads(content)

        # Zapisz w pamięci podręcznej
        if len(EXPLAIN_WORD_CACHE) > 2000:
            EXPLAIN_WORD_CACHE.clear()
        EXPLAIN_WORD_CACHE[cache_key] = parsed_json

        return jsonify(parsed_json)
    except json.JSONDecodeError as e:
        print(f"Błąd parsowania JSON z AI w explain-word: {content}. Error: {e}")
        return jsonify({"error": "AI zwróciło nieprawidłowy format słownika.", "raw_content": content}), 500
    except (KeyError, IndexError) as e:
        return jsonify({"error": "Nie udało się wyjaśnić tekstu", "details": str(e)}), 500
    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Błąd połączenia z API: {str(e)}"}), 500
    except Exception as e:
        return jsonify({"error": f"Błąd połączenia z AI: {str(e)}"}), 500

@app.route("/api/media/explain-joke", methods=['POST'])
def explain_joke():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    text_to_explain = data.get("text")
    if not text_to_explain:
        return jsonify({"error": "Brak tekstu do wyjaśnienia"}), 400

    context_before = data.get("context_before", "")
    context_after = data.get("context_after", "")
    video_title = data.get("video_title", "")

    explain_prompt = (
        f"Analizujesz fragment z występu stand-upowego zatytułowanego: '{video_title}'.\n"
    )
    if context_before:
        explain_prompt += f"Poprzedzający kontekst wypowiedzi: '{context_before}'.\n"
    
    explain_prompt += f"Bieżący fragment do szczegółowego objaśnienia: '{text_to_explain}'.\n"
    
    if context_after:
        explain_prompt += f"Następujący kontekst wypowiedzi: '{context_after}'.\n"

    explain_prompt += (
        f"\nPrzeanalizuj i wyjaśnij bieżący fragment po polsku, biorąc pod uwagę podany kontekst i temat występu.\n"
        f"Musisz odpowiedzieć WYŁĄCZNIE obiektem JSON. Nie dołączaj żadnych znaczników markdown typu ```json ani żadnego innego tekstu przed lub po JSON. Odpowiedz TYLKO poprawnym JSON.\n\n"
        f"Struktura JSON musi dokładnie odpowiadać temu wzorowi:\n"
        f"{{\n"
        f"  \"literal_meaning\": \"Dosłowne znaczenie po polsku\",\n"
        f"  \"cultural_context\": \"Kontekst kulturowy, odniesienia społeczne lub popkulturowe w USA/UK po polsku (jeśli brak, wpisz 'Brak szczególnych odniesień kulturowych')\",\n"
        f"  \"wordplay\": \"Analiza gier słownych, dwuznaczności lub humoru po polsku (jeśli brak, wpisz 'Brak gry słów')\",\n"
        f"  \"sarcasm\": \"Informacja o tonie, stopniu sarkazmu, intonacji po polsku\",\n"
        f"  \"explanation\": \"Pełne wyjaśnienie humoru i sensu żartu w szerszym kontekście całej wypowiedzi po polsku\"\n"
        f"}}\n"
    )

    try:
        system_prompt = "Jesteś ekspertem od języka angielskiego, amerykańskiego humoru, slangu oraz popkultury. Twoim celem jest edukacyjne i zabawne wyjaśnienie fragmentów stand-upu."
        output_data = query_deepseek_with_system(system_prompt, explain_prompt)
        content = output_data['choices'][0]['message']['content'].strip()

        # Clean markdown code blocks if present
        if content.startswith('```json'):
            content = content[7:]
        elif content.startswith('```'):
            content = content[3:]
        if content.endswith('```'):
            content = content[:-3]
        content = content.strip()

        parsed_json = json.loads(content)
        return jsonify(parsed_json)
    except json.JSONDecodeError as e:
        print(f"Błąd parsowania JSON z DeepSeek w explain-joke: {content}. Error: {e}")
        return jsonify({"error": "AI zwróciło nieprawidłowy format wyjaśnienia.", "raw_content": content}), 500
    except (KeyError, IndexError) as e:
        print(f"Błąd w explain-joke: {e}")
        return jsonify({"error": "Nie udało się wyjaśnić tekstu", "details": str(e)}), 500
    except requests.exceptions.RequestException as e:
        print(f"Błąd połączenia w explain-joke: {e}")
        return jsonify({"error": f"Błąd połączenia z DeepSeek API: {str(e)}"}), 500

ENGLISH_ABBREVIATIONS = {
    'mr.', 'mrs.', 'ms.', 'dr.', 'prof.', 'sr.', 'jr.', 'vs.', 'e.g.', 'i.e.',
    'etc.', 'st.', 'u.s.', 'u.k.', 'gen.', 'gov.', 'jan.', 'feb.', 'mar.', 'apr.',
    'jun.', 'jul.', 'aug.', 'sept.', 'oct.', 'nov.', 'dec.', 'a.m.', 'p.m.', 'no.', 'vol.', 'ai.', 'ceo.'
}

# Słowa, które BEZWZGLĘDNIE NIE MOGĄ zakończyć zdania (nawet jeśli transkrypcja zawiera tam kropkę)
STRICT_DANGLING_END_WORDS = {
    'a', 'an', 'the', 'my', 'your', 'his', 'her', 'its', 'our', 'their',
    'every', 'each', 'either', 'neither', 'another', 'whose',
    'of', 'to', 'for', 'with', 'at', 'from', 'into', 'onto', 'towards', 'toward',
    'upon', 'during', 'without', 'between', 'among', 'throughout', 'despite', 'unto',
    'and', 'but', 'or', 'nor', 'because', 'although', 'whereas', 'unless',
    'until', 'since', 'whether', 'than',
    'which', 'whom'
}

# Słowa, które w mowie bez interpunkcji wskazują na trwający, niedokończony fragment myśli
UNPUNCTUATED_DANGLING_WORDS = STRICT_DANGLING_END_WORDS | {
    'this', 'that', 'these', 'those', 'some', 'any', 'no',
    'in', 'on', 'by', 'about', 'as', 'like', 'through', 'after', 'over', 'out',
    'against', 'before', 'under', 'around', 'behind', 'across', 'within', 'besides', 'via', 'per',
    'so', 'if', 'while', 'though', 'even',
    'is', 'am', 'are', 'was', 'were', 'be', 'been', 'being',
    'have', 'has', 'had', 'having', 'do', 'does', 'did',
    'will', 'would', 'shall', 'should', 'can', 'could', 'may', 'might', 'must',
    "haven't", "hasn't", "hadn't", "isn't", "aren't", "wasn't", "weren't",
    "don't", "doesn't", "didn't", "won't", "wouldn't", "can't", "cannot",
    "couldn't", "shouldn't", "mightn't", "mustn't",
    "'s", "'re", "'ve", "'d", "'ll", "'m", 'gonna', 'wanna', 'gotta',
    'what', 'whatever', 'whoever', 'where', 'when', 'why', 'how', 'who',
    'very', 'too', 'quite', 'more', 'most', 'such', 'really', 'extremely', 'pretty', 'fairly', 'just', 'only',
    'many', 'much', 'few', 'fewer', 'several', 'all', 'both', 'lot', 'lots', 'tons', 'plenty', 'couple',
    'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'first', 'second', 'third',
    'big', 'small', 'good', 'bad', 'great', 'new', 'old', 'real', 'different', 'important', 'main',
    'huge', 'major', 'key', 'hard', 'easy', 'high', 'low', 'early', 'late', 'whole', 'entire',
    'specific', 'general', 'strong', 'clear', 'long', 'short', 'positive', 'negative', 'human', 'social',
    'financial', 'economic', 'political', 'personal', 'open', 'free', 'true', 'certain', 'sure', 'same',
    'able', 'likely', 'little', 'large', 'deep', 'simple', 'difficult', 'fine', 'nice',
    'cyber', 'online', 'digital', 'meta', 'tech',
    'talking', 'talk', 'making', 'make', 'made', 'think', 'thinking', 'looking', 'look', 'going',
    'feel', 'feeling', 'call', 'calling', 'said', 'say', 'saying'
}

DANGLING_PHRASES = [
    'such as', 'as well as', 'due to', 'because of', 'in order to',
    'so that', 'as if', 'as though', 'going to', 'want to', 'have to',
    'has to', 'had to', 'used to', 'out of', 'instead of', 'according to',
    'based on', 'prior to', 'next to', 'up to', 'kind of', 'sort of',
    'type of', 'a lot of', 'lots of', 'part of', 'in terms of', 'more of',
    'less of', 'you know', 'i mean', 'as long as', 'make sure', 'making sure',
    'made sure', 'point of view', 'focus on', 'rely on', 'depend on',
    'talking about', 'talk about', 'think about', 'thinking about',
    'stands for', 'stand for', 'as opposed to', 'on top of', 'ahead of', 'in front of'
]

NON_STARTER_WORDS = {
    'stands', 'stand', 'stood', 'leads', 'lead', 'led', 'connect', 'connects', 'connected',
    'creates', 'create', 'created', 'means', 'mean', 'meant', 'requires', 'require',
    'depends', 'depend', 'shows', 'show', 'showed', 'works', 'work', 'worked',
    'helps', 'help', 'helped', 'allows', 'allow', 'allowed', 'makes', 'make', 'made',
    'gives', 'give', 'gave', 'takes', 'take', 'took', 'brings', 'bring', 'brought',
    'about', 'sure', 'know', 'possible', 'widely', 'than', 'opposed', 'including'
}

ENGLISH_SENTENCE_STARTERS = {
    'so', 'and', 'but', 'because', 'or', 'well', 'now', 'then', 'also', 'actually',
    'in fact', 'plus', 'anyway', 'meanwhile', 'however', 'if', 'when', 'while',
    'although', 'though', 'since', 'after', 'before', 'unless', 'until',
    'i', 'you', 'we', 'they', 'he', 'she', 'it', 'there', 'that', 'this', 'these',
    'those', 'what', 'why', 'how', 'where', 'who', 'right', 'okay', 'sure', 'yeah', 'yes', 'no'
}

def clean_backend_text(text):
    if not text:
        return ""
    text = re.sub(r'>>+', '', text)
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'[,;:\-]+([.?!])', r'\1', text)
    return text.strip()

def has_strict_dangling_end(text):
    if not text:
        return False
    stripped = re.sub(r'[.,!?;:"\'’”\]]+$', '', text.strip()).strip()
    if not stripped:
        return False
    lower = stripped.lower()
    for phrase in ['such as', 'due to', 'because of', 'in order to', 'out of', 'instead of']:
        if lower.endswith(phrase):
            return True
    words = lower.split()
    last_word = re.sub(r"[^a-z0-9']", "", words[-1]) if words else ""
    return last_word in STRICT_DANGLING_END_WORDS

def has_unpunctuated_dangling_end(text):
    if not text:
        return False
    stripped = re.sub(r'[.,!?;:"\'’”\]]+$', '', text.strip()).strip()
    if not stripped:
        return False
    lower = stripped.lower()
    for phrase in DANGLING_PHRASES:
        if lower.endswith(phrase):
            return True
    words = lower.split()
    last_word = re.sub(r"[^a-z0-9']", "", words[-1]) if words else ""
    return last_word in UNPUNCTUATED_DANGLING_WORDS

def is_sentence_end_backend(text):
    if not text:
        return False
    trimmed = text.strip()
    if not trimmed:
        return False
    if (trimmed.startswith('(') and trimmed.endswith(')')) or (trimmed.startswith('[') and trimmed.endswith(']')):
        return True
    stripped = trimmed.rstrip('\"\'’”)]')
    if not stripped:
        return False
    if stripped[-1] in ('.', '?', '!'):
        words = stripped.split()
        if not words:
            return False
        last_word = re.sub(r"[^a-z0-9.']", "", words[-1].lower())
        clean_word = last_word.rstrip('.')
        if last_word in ENGLISH_ABBREVIATIONS or clean_word in ENGLISH_ABBREVIATIONS:
            return False
        if clean_word in STRICT_DANGLING_END_WORDS:
            return False
        if has_strict_dangling_end(stripped[:-1]):
            return False
        return True
    return False

def format_continuation_backend(seg_text, prev_text=""):
    if not seg_text:
        return ""
    words = seg_text.split()
    if not words:
        return seg_text
    first_word = words[0]
    
    if prev_text:
        prev_words = prev_text.strip().rstrip('\"\'’”)]').split()
        if prev_words:
            last_prev = prev_words[-1].lower()
            if last_prev in ENGLISH_ABBREVIATIONS or last_prev.rstrip('.') in ENGLISH_ABBREVIATIONS:
                return seg_text

    if first_word in ("I", "I'm", "I've", "I'll", "I'd") or first_word.startswith("I'"):
        return seg_text
    if len(first_word) > 1 and first_word.isupper() and first_word.isalnum():
        return seg_text
        
    lowered_first = first_word[:1].lower() + first_word[1:]
    return seg_text.replace(first_word, lowered_first, 1)

def split_long_unpunctuated_clause_backend(text):
    if not text:
        return []
    words = text.strip().split()
    if not words:
        return []
    if len(words) <= 22:
        s = clean_backend_text(" ".join(words))
        s = re.sub(r'[,;:\-]+$', '', s).strip()
        s = s[:1].upper() + s[1:]
        if not re.search(r'[.?!]["\'’”\)]?$', s):
            s += "."
        return [s]

    results = []
    curr_words = []

    for i in range(len(words)):
        curr_words.append(words[i])
        count = len(curr_words)
        remaining = len(words) - (i + 1)

        if count >= 12 and remaining >= 5:
            next_word = re.sub(r"[^a-z']", "", (words[i + 1] or "").lower())
            next_two = (next_word + " " + re.sub(r"[^a-z']", "", (words[i + 2] or "").lower())) if i + 2 < len(words) else ""
            is_starter = next_word in ENGLISH_SENTENCE_STARTERS or next_two in ENGLISH_SENTENCE_STARTERS
            is_invalid = next_word in NON_STARTER_WORDS
            curr_last = re.sub(r"[^a-z']", "", (words[i] or "").lower())
            is_curr_dangling = curr_last in UNPUNCTUATED_DANGLING_WORDS

            if not is_curr_dangling and not is_invalid and ((count >= 12 and is_starter) or count >= 20):
                sent = clean_backend_text(" ".join(curr_words))
                sent = re.sub(r'[,;:\-]+$', '', sent).strip()
                sent = sent[:1].upper() + sent[1:]
                if not re.search(r'[.?!]["\'’”\)]?$', sent):
                    sent += "."
                results.append(sent)
                curr_words = []

    if curr_words:
        sent = clean_backend_text(" ".join(curr_words))
        sent = re.sub(r'[,;:\-]+$', '', sent).strip()
        if results and len(curr_words) < 5:
            prev = results[-1]
            if prev.endswith('.'):
                prev = prev[:-1]
            results[-1] = f"{prev} {format_continuation_backend(sent, prev)}."
        else:
            sent = sent[:1].upper() + sent[1:]
            if not re.search(r'[.?!]["\'’”\)]?$', sent):
                sent += "."
            results.append(sent)

    return results

def split_into_complete_sentences_backend(text):
    if not text:
        return []
    trimmed = text.strip()
    if not trimmed:
        return []

    pattern = r'(.+?[.?!][\"\'’”\)]?)(?:\s+(?=[A-Z0-9\"\'“\(])|$)'
    matches = re.findall(pattern, trimmed)
    raw_pieces = []
    if not matches:
        raw_pieces = [trimmed]
    else:
        curr = ""
        for m in matches:
            candidate = (curr + " " + m).strip() if curr else m.strip()
            if not is_sentence_end_backend(candidate):
                curr = candidate
                continue
            raw_pieces.append(candidate)
            curr = ""
        if curr:
            if raw_pieces:
                raw_pieces[-1] = raw_pieces[-1] + " " + curr
            else:
                raw_pieces.append(curr)
                
    final_sentences = []
    for piece in raw_pieces:
        words = piece.split()
        if len(words) > 24:
            final_sentences.extend(split_long_unpunctuated_clause_backend(piece))
        else:
            s = clean_backend_text(piece)
            s = re.sub(r'[,;:\-]+$', '', s).strip()
            s = s[:1].upper() + s[1:]
            if not re.search(r'[.?!]["\'’”\)]?$', s):
                s += "."
            final_sentences.append(s)

    return final_sentences

def aggregate_transcript(entries):
    if not entries:
        return []

    # Faza 1: Preprocessing segmentów
    preprocessed = []
    for entry in entries:
        text = entry.get('text', '').strip()
        start = entry.get('start', 0.0)
        end = entry.get('end', 0.0)
        if not text:
            continue
        
        is_speaker = '>>' in text
        cleaned_text = clean_backend_text(text)
        if not cleaned_text:
            continue

        # Szukanie zdań wewnątrz pojedynczego segmentu
        pattern = r'(.+?[.?!][\"\'’”\)]?)(?:\s+(?=[A-Z0-9\"\'“\(])|$)'
        matches = [m.strip() for m in re.findall(pattern, cleaned_text) if m.strip()]
        if len(matches) > 1:
            total_len = sum(len(m) for m in matches)
            dur = max(0.0, end - start)
            c_start = start
            for idx, m in enumerate(matches):
                frac = len(m) / total_len if total_len > 0 else 1.0 / len(matches)
                c_end = end if idx == len(matches) - 1 else round(c_start + frac * dur, 2)
                preprocessed.append({
                    "start": round(c_start, 2),
                    "end": round(c_end, 2),
                    "text": m,
                    "is_speaker": is_speaker if idx == 0 else False
                })
                c_start = c_end
        else:
            preprocessed.append({
                "start": round(start, 2),
                "end": round(end, 2),
                "text": cleaned_text,
                "is_speaker": is_speaker
            })

    # Faza 2: Łączenie z lingwistycznymi regułami
    cards = []
    curr = None

    for seg in preprocessed:
        if curr is None:
            curr = {
                "start": seg["start"],
                "end": seg["end"],
                "text": seg["text"],
                "word_count": len(seg["text"].split()),
                "is_speaker": seg["is_speaker"]
            }
            continue

        prev_text = curr["text"]
        prev_words = curr["word_count"]
        gap = seg["start"] - curr["end"]
        words_in_seg = seg["text"].split()
        next_first_word = re.sub(r"[^a-z']", "", words_in_seg[0].lower()) if words_in_seg else ""
        next_two_words = " ".join([re.sub(r"[^a-z']", "", w.lower()) for w in words_in_seg[:2]]) if len(words_in_seg) >= 2 else next_first_word
        ends_punc = is_sentence_end_backend(prev_text)
        is_dangling = has_unpunctuated_dangling_end(prev_text)
        is_strict_dangling = has_strict_dangling_end(prev_text)
        is_invalid_starter = next_first_word in NON_STARTER_WORDS
        is_as_modifier = (next_first_word == "as" and (len(words_in_seg) < 2 or re.sub(r"[^a-z']", "", words_in_seg[1].lower()) not in {"we", "i", "you", "they", "he", "she", "it"}))

        should_split = False
        if seg.get("is_speaker"):
            should_split = True
        elif ends_punc and not is_strict_dangling:
            should_split = True
        elif not is_dangling and not is_invalid_starter and not is_as_modifier:
            if gap >= 0.8 and prev_words >= 7:
                should_split = True
            elif prev_words >= 12 and (next_first_word in ENGLISH_SENTENCE_STARTERS or next_two_words in ENGLISH_SENTENCE_STARTERS):
                should_split = True
            elif prev_words >= 22:
                should_split = True

        carry_over_word = ""
        if not should_split and prev_words >= 14 and (next_first_word in ENGLISH_SENTENCE_STARTERS or next_two_words in ENGLISH_SENTENCE_STARTERS):
            m_conj = re.search(r'\s+(and|but|so|or)\s*$', prev_text, re.IGNORECASE)
            if m_conj:
                carry_over_word = m_conj.group(1)
                should_split = True

        if should_split:
            s = curr["text"].strip()
            if carry_over_word:
                last_idx = s.rfind(carry_over_word)
                if last_idx != -1:
                    s = s[:last_idx].strip()
            s = clean_backend_text(s)
            s = re.sub(r'[,;:\-]+$', '', s).strip()
            s = s[:1].upper() + s[1:]
            if not re.search(r'[.?!]["\'’”\)]?$', s):
                s += "."
            curr["text"] = s
            cards.append(curr)

            start_text = seg["text"]
            if carry_over_word:
                cap_conj = carry_over_word.capitalize()
                start_text = f"{cap_conj} {start_text}"
            curr = {
                "start": seg["start"],
                "end": seg["end"],
                "text": start_text,
                "word_count": len(start_text.split()),
                "is_speaker": seg["is_speaker"]
            }
        else:
            curr["end"] = max(curr["end"], seg["end"])
            clean_prev = curr["text"].strip()
            if is_strict_dangling:
                clean_prev = re.sub(r'[.,;:]+$', '', clean_prev)
            cont_text = format_continuation_backend(seg["text"], clean_prev) if (not ends_punc or is_strict_dangling) else seg["text"]
            if clean_prev.endswith('-') or cont_text.startswith('\''):
                curr["text"] = clean_prev + cont_text
            else:
                curr["text"] = clean_prev + " " + cont_text
            curr["word_count"] = len(curr["text"].split())

    if curr:
        s = clean_backend_text(curr["text"])
        s = re.sub(r'[,;:\-]+$', '', s).strip()
        s = s[:1].upper() + s[1:]
        if not re.search(r'[.?!]["\'’”\)]?$', s):
            s += "."
        curr["text"] = s
        cards.append(curr)

    # Faza 3: Stitching sierot i wiszących fraz
    stitched = []
    for i in range(len(cards)):
        c = cards[i]
        words = c["text"].split()
        if len(words) <= 2 and i < len(cards) - 1 and not cards[i + 1].get("is_speaker"):
            cards[i + 1]["start"] = c["start"]
            prefix = re.sub(r'[.?!]+$', '', c["text"]).strip()
            next_first = cards[i + 1]["text"][:1].lower() + cards[i + 1]["text"][1:]
            cards[i + 1]["text"] = f"{prefix}, {next_first}"
        elif i < len(cards) - 1 and has_strict_dangling_end(c["text"]):
            next_seg = cards[i + 1]
            clean_curr = re.sub(r'[.,;:]+$', '', c["text"])
            next_text = format_continuation_backend(next_seg["text"], clean_curr)
            cards[i + 1] = {
                "start": c["start"],
                "end": next_seg["end"],
                "text": f"{clean_curr} {next_text}",
                "word_count": len(f"{clean_curr} {next_text}".split()),
                "is_speaker": c.get("is_speaker", False)
            }
        else:
            stitched.append({
                "start": round(c["start"], 2),
                "end": round(c["end"], 2),
                "text": c["text"]
            })

    return stitched


ENGLISH_COMMON_WORDS = {
    "the", "and", "to", "of", "in", "is", "it", "that", "you", "for", "with", "on", "as",
    "are", "this", "was", "be", "at", "have", "from", "or", "by", "not", "but", "what",
    "all", "were", "we", "when", "your", "can", "there", "an", "their", "they", "which",
    "will", "would", "about", "up", "out", "if", "who", "get", "go", "me", "my", "so",
    "just", "like", "know", "people", "time", "how", "one", "he", "she", "his", "her",
    "do", "don't", "it's", "i'm", "we're", "that's", "there's", "you're", "they're",
    "has", "had", "been", "into", "more", "other", "some", "could", "them", "see",
    "than", "then", "now", "look", "only", "come", "its", "over", "think", "also",
    "back", "after", "use", "two", "our", "work", "first", "well", "way", "even",
    "new", "want", "because", "any", "these", "give", "day", "most", "us", "i", "a"
}


def is_english_transcript(segments):
    """
    Weryfikuje, czy przekazana lista segmentów napisów jest w języku angielskim.
    Odrzuca napisy w innych alfabetach (np. arabskim, cyrylicy, chińskim) oraz
    w innych językach łacińskich, aby uniknąć niepotrzebnych kosztów przetwarzania AI i tłumaczeń.
    """
    if not segments or not isinstance(segments, list):
        return False

    sample_texts = []
    for seg in segments[:80]:
        if isinstance(seg, dict):
            seg_lang = str(seg.get("lang") or seg.get("language") or "").strip().lower()
            if seg_lang and not (seg_lang == "en" or seg_lang.startswith("en-") or seg_lang.startswith("en_")):
                return False
            t = (seg.get("text") or "").strip()
            if t:
                sample_texts.append(t)
        elif isinstance(seg, str) and seg.strip():
            sample_texts.append(seg.strip())

    combined = " ".join(sample_texts).strip()
    if not combined:
        return False

    latin_count = 0
    non_latin_alpha_count = 0
    for ch in combined:
        if 'a' <= ch <= 'z' or 'A' <= ch <= 'Z':
            latin_count += 1
        elif ch.isalpha():
            non_latin_alpha_count += 1

    total_alpha = latin_count + non_latin_alpha_count
    if total_alpha == 0:
        return False

    if (latin_count / total_alpha) < 0.90:
        return False

    words = re.findall(r"[a-z']+", combined.lower())
    if not words:
        return False

    if len(words) >= 12:
        en_hits = sum(1 for w in words if w in ENGLISH_COMMON_WORDS)
        if (en_hits / len(words)) < 0.10:
            return False

    return True


def semantic_group_transcript(entries):
    if not entries:
        return []
    if not is_english_transcript(entries):
        print("semantic_group_transcript: Odrzucono nieangielskie napisy przed wywołaniem LLM (ochrona kosztów).", flush=True)
        return []
    
    if not API_TOKEN:
        print("Brak API_TOKEN. Używam domyślnej agregacji regułowej.")
        return aggregate_transcript(entries)

    # Przygotuj wpisy z indeksami
    indexed_entries = [{"id": i, "text": entry["text"], "start": entry["start"], "end": entry["end"]} for i, entry in enumerate(entries)]
    
    # Ochrona kosztów: maksymalnie 15 chunków LLM (900 segmentów); reszta grupowana regułowo bez kosztów API
    max_ai_chunks = 15
    chunk_size = 60
    all_chunks = [indexed_entries[i:i+chunk_size] for i in range(0, len(indexed_entries), chunk_size)]
    chunks = all_chunks[:max_ai_chunks]
    overflow_entries = [item for ch in all_chunks[max_ai_chunks:] for item in ch]
    
    system_prompt = (
        "You are an expert audio transcription editor. Your job is to take a list of sequential transcript segments "
        "(each with an 'id' and 'text') and group them strictly into single, complete sentences (from period to period).\n"
        "CRITICAL RULES:\n"
        "1. Each merged group MUST represent exactly ONE complete sentence. Every group MUST end with a final sentence punctuation mark ('.', '?', or '!').\n"
        "2. NEVER combine multiple complete sentences into a single group. Each sentence must have its own separate card.\n"
        "3. NEVER split a single sentence in half or into smaller parts. A sentence must always be kept 100% whole on a single card (from its beginning capital letter to its ending period/question/exclamation mark).\n"
        "4. Ensure proper punctuation and capitalization are added to the merged text.\n"
        "5. The IDs in each group must be consecutive and include all segments.\n"
        "Respond ONLY with a JSON array of objects, each containing:\n"
        "- 'ids': a list of integers representing the consecutive segment IDs merged to form this single sentence.\n"
        "- 'text': the punctuated and capitalized text for the sentence.\n"
        "Example:\n"
        "[\n"
        "  {\"ids\": [0, 1], \"text\": \"Hello, my name is John.\"},\n"
        "  {\"ids\": [2, 3], \"text\": \"How are you doing today?\"},\n"
        "  {\"ids\": [4], \"text\": \"I am doing great!\"}\n"
        "]\n"
        "Do not include any explanation or markdown formatting other than raw JSON."
    )

    def process_chunk(chunk, chunk_index):
        user_prompt = json.dumps([{"id": e["id"], "text": e["text"]} for e in chunk], ensure_ascii=False)
        try:
            response_data = query_deepseek_with_system(system_prompt, user_prompt)
            content = response_data["choices"][0]["message"]["content"].strip()
            
            # Oczyszczenie z markdown ```json ... ```
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            content = content.strip()
            
            # Znalezienie granic tablicy JSON
            start_idx = content.find('[')
            end_idx = content.rfind(']')
            if start_idx != -1 and end_idx != -1:
                content = content[start_idx:end_idx+1]
            
            chunk_groups = json.loads(content)
            
            chunk_results = []
            for group in chunk_groups:
                g_ids = group.get("ids", [])
                g_text = group.get("text", "")
                if not g_ids:
                    continue
                    
                group_entries = [indexed_entries[idx] for idx in g_ids if 0 <= idx < len(indexed_entries)]
                if not group_entries:
                    continue
                    
                group_entries.sort(key=lambda x: x["start"])
                
                chunk_results.append({
                    "start": group_entries[0]["start"],
                    "end": group_entries[-1]["end"],
                    "text": g_text
                })
            return chunk_results
        except Exception as e:
            print(f"Błąd podczas semantycznego grupowania chunk {chunk_index}: {e}. Używam domyślnej agregacji dla tego fragmentu.")
            chunk_raw_entries = [{"text": e["text"], "start": e["start"], "end": e["end"]} for e in chunk]
            return aggregate_transcript(chunk_raw_entries)

    from concurrent.futures import ThreadPoolExecutor
    grouped_results = []
    
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(process_chunk, chunk, idx) for idx, chunk in enumerate(chunks)]
        for idx, future in enumerate(futures):
            try:
                chunk_results = future.result()
                grouped_results.extend(chunk_results)
            except Exception as fut_err:
                print(f"Błąd krytyczny wątku w chunk {idx}: {fut_err}")

    if overflow_entries:
        grouped_results.extend(aggregate_transcript(overflow_entries))

    return aggregate_transcript(grouped_results)


def parse_transcript_text(content, ext=''):
    import json, html, re, xml.etree.ElementTree as ET
    entries = []
    content = (content or "").strip()
    if not content:
        return entries

    # 1. JSON3
    if content.startswith('{') and ('events' in content or 'wireMagic' in content):
        try:
            data = json.loads(content)
            for ev in data.get('events', []):
                if 'segs' in ev and 'tStartMs' in ev:
                    start = round(ev['tStartMs'] / 1000.0, 2)
                    dur = round(ev.get('dDurationMs', 0) / 1000.0, 2)
                    end = round(start + dur, 2)
                    text = ''.join(s.get('utf8', '') for s in ev['segs']).replace('\n', ' ').strip()
                    if text and text != '\n':
                        entries.append({'start': start, 'end': end, 'text': text})
            if entries:
                return entries
        except Exception:
            pass

    # 2. XML / srv1 / srv2 / srv3 / ttml
    if content.startswith('<'):
        try:
            root = ET.fromstring(content)
            for text_tag in root.findall('.//text'):
                start = round(float(text_tag.get('start', 0)), 2)
                dur = round(float(text_tag.get('dur', 0)), 2)
                end = round(start + dur, 2)
                text = html.unescape(text_tag.text or '').replace('\n', ' ').strip()
                if text:
                    entries.append({'start': start, 'end': end, 'text': text})
            if entries:
                return entries
        except Exception:
            pass

    # 3. VTT / SRT
    cue_pattern = re.compile(r'(?:(\d+):)?(\d{1,2}):(\d{2})[,\.](\d+)\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[,\.](\d+)')
    lines = content.replace('\r\n', '\n').split('\n')
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        match = cue_pattern.search(line)
        if match:
            sh1, sm1, ss1, sms1, sh2, sm2, ss2, sms2 = match.groups()
            h1 = int(sh1) if sh1 else 0
            start = round(h1 * 3600 + int(sm1) * 60 + int(ss1) + int(sms1) / (10 ** len(sms1)), 2)
            h2 = int(sh2) if sh2 else 0
            end = round(h2 * 3600 + int(sm2) * 60 + int(ss2) + int(sms2) / (10 ** len(sms2)), 2)
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip() and not cue_pattern.search(lines[i]):
                clean = re.sub(r'<[^>]+>', '', lines[i].strip())
                if clean:
                    text_lines.append(clean)
                i += 1
            text = ' '.join(text_lines).strip()
            if text:
                entries.append({'start': start, 'end': end, 'text': text})
        else:
            i += 1

    return entries


def parse_srt(srt_text):
    return parse_transcript_text(srt_text, ext='srt')


def fetch_youtube_captions_robust(video_id):
    """
    Pobiera napisy angielskie (manualne lub automatyczne) z YouTube
    z ominięciem blokad Cloud Run / datacenter IP dzięki dedykowanemu RapidAPI proxy
    oraz klientom mobilnym w yt-dlp.
    """
    formatted = []
    video_title = None

    # Pobranie tytułu z szybkiego oEmbed (działa zawsze, 0 blokad IP)
    try:
        oe_res = requests.get(f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json", timeout=4)
        if oe_res.ok:
            video_title = oe_res.json().get("title")
    except Exception:
        pass

    # 0. RapidAPI YouTube Transcript (100% odporne na blokady datacenter Cloud Run)
    # ZAWSZE wymuszamy język angielski (lang=en / en-US / en-GB) i weryfikujemy treść przed zwróceniem!
    rapidapi_key = os.getenv("RAPIDAPI_KEY")
    rapidapi_host = os.getenv("RAPIDAPI_YOUTUBE_HOST", "youtube-transcript3.p.rapidapi.com")
    if rapidapi_key:
        print(f"fetch_youtube_captions_robust: pobieranie angielskich napisów przez RapidAPI ({rapidapi_host}) dla {video_id}...", flush=True)
        url = f"https://{rapidapi_host}/api/transcript-with-url"
        headers = {
            "x-rapidapi-key": rapidapi_key,
            "x-rapidapi-host": rapidapi_host
        }
        import html
        for target_lang in ["en", "en-US", "en-GB"]:
            try:
                resp_en = requests.get(
                    url,
                    headers=headers,
                    params={"url": f"https://www.youtube.com/watch?v={video_id}", "lang": target_lang},
                    timeout=10
                )
                data_en = resp_en.json() if resp_en.ok else {}
                raw_list = data_en.get("transcript") if isinstance(data_en, dict) else None
                if isinstance(raw_list, list) and len(raw_list) > 0:
                    candidate_formatted = []
                    for item in raw_list:
                        item_lang = str(item.get("lang") or item.get("language") or "").strip().lower()
                        if item_lang and not (item_lang == "en" or item_lang.startswith("en-") or item_lang.startswith("en_")):
                            continue
                        raw_text = item.get("text", "")
                        text = html.unescape(raw_text).replace('\n', ' ').strip()
                        if not text:
                            continue
                        try:
                            start = round(float(item.get("offset", 0)), 2)
                            duration = round(float(item.get("duration", 0)), 2)
                            end = round(start + duration, 2)
                        except (ValueError, TypeError):
                            continue
                        candidate_formatted.append({
                            "start": start,
                            "end": end,
                            "text": text
                        })
                    if candidate_formatted and is_english_transcript(candidate_formatted):
                        formatted = candidate_formatted
                        print(f"fetch_youtube_captions_robust: RapidAPI (lang={target_lang}) pobrało {len(formatted)} angielskich segmentów dla {video_id}", flush=True)
                        return formatted, video_title
                    elif candidate_formatted:
                        print(f"fetch_youtube_captions_robust: RapidAPI (lang={target_lang}) zwróciło nieangielskie napisy dla {video_id} - odrzucono!", flush=True)
            except Exception as r_err:
                print(f"RapidAPI próba (lang={target_lang}) dla {video_id} błąd: {r_err}", flush=True)

    # 1. yt-dlp z klientami ios/android (bez mweb, który wywołuje bot-block na datacenter IP)
    try:
        import yt_dlp
        ydl_opts = {
            'skip_download': True,
            'quiet': True,
            'no_warnings': True,
            'extractor_args': {
                'youtube': {
                    'player_client': ['android', 'ios']
                }
            }
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            if info.get("title"):
                video_title = info.get("title")

            subtitles = info.get('subtitles', {}) or {}
            auto_captions = info.get('automatic_captions', {}) or {}

            en_candidates = []
            allowed_en_codes = {'en', 'en-orig', 'en-us', 'en-gb', 'en-ca', 'en-au', 'en-in', 'a.en'}
            for pool in [subtitles, auto_captions]:
                for code in ['en', 'en-orig', 'en-US', 'en-GB', 'en-CA', 'en-AU', 'a.en']:
                    if code in pool:
                        en_candidates.append(pool[code])
                for code, tracks in pool.items():
                    code_low = code.lower()
                    if (code_low in allowed_en_codes or code_low.startswith('en-')) and tracks not in en_candidates:
                        en_candidates.append(tracks)

            for track_list in en_candidates:
                if formatted:
                    break
                for preferred_ext in ['json3', 'srv1', 'vtt', 'srt']:
                    track = next((t for t in track_list if t.get('ext') == preferred_ext and t.get('url')), None)
                    if not track and preferred_ext == 'srv1':
                        track = next((t for t in track_list if 'srv' in t.get('ext', '') and t.get('url')), None)
                    if track:
                        try:
                            res = requests.get(track['url'], headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}, timeout=12)
                            if res.ok and res.text:
                                parsed = parse_transcript_text(res.text, ext=track.get('ext', ''))
                                if parsed and is_english_transcript(parsed):
                                    formatted = parsed
                                    print(f"fetch_youtube_captions_robust: pobrano {len(formatted)} angielskich segmentów ({preferred_ext}) dla {video_id}", flush=True)
                                    break
                        except Exception as req_err:
                            print(f"Błąd pobierania napisów {preferred_ext}: {req_err}", flush=True)
    except Exception as ytdlp_err:
        print(f"fetch_youtube_captions_robust yt-dlp error dla {video_id}: {ytdlp_err}", flush=True)

    # 2. youtube-transcript-api fallback
    if not formatted:
        try:
            from youtube_transcript_api import YouTubeTranscriptApi
            api = YouTubeTranscriptApi()
            transcript = api.fetch(video_id, languages=['en', 'en-US', 'en-GB', 'en-CA', 'en-AU'])
            candidate_formatted = []
            for entry in transcript:
                start = round(entry.start, 2)
                duration = round(entry.duration, 2)
                end = round(start + duration, 2)
                text = entry.text.replace('\n', ' ').strip()
                if text:
                    candidate_formatted.append({"start": start, "end": end, "text": text})
            if candidate_formatted and is_english_transcript(candidate_formatted):
                formatted = candidate_formatted
                print(f"fetch_youtube_captions_robust: pobrano z youtube-transcript-api ({len(formatted)} segm.)", flush=True)
        except Exception as yt_api_err:
            print(f"fetch_youtube_captions_robust youtube-transcript-api error: {yt_api_err}", flush=True)

    # 3. pytubefix fallback
    if not formatted:
        try:
            from pytubefix import YouTube
            url = f"https://youtube.com/watch?v={video_id}"
            yt = YouTube(url, client='WEB')
            caption = yt.captions.get('en') or yt.captions.get('a.en')
            if not caption:
                for c_code in yt.captions:
                    c_low = str(c_code).lower()
                    if c_low == 'en' or c_low.startswith('en-') or c_low.endswith('.en'):
                        caption = yt.captions[c_code]
                        break
            if caption:
                srt_data = caption.generate_srt_captions()
                parsed = parse_transcript_text(srt_data, ext='srt')
                if parsed and is_english_transcript(parsed):
                    formatted = parsed
        except Exception as py_err:
            print(f"fetch_youtube_captions_robust pytubefix error: {py_err}", flush=True)

    return formatted, video_title

def parse_manual_transcript(raw_text):
    import re
    lines = [line.strip() for line in raw_text.split('\n') if line.strip()]
    temp_entries = []
    
    def ts_to_secs(ts_str):
        try:
            parts = list(map(int, ts_str.split(':')))
            if len(parts) == 2:
                return parts[0] * 60 + parts[1]
            elif len(parts) == 3:
                return parts[0] * 3600 + parts[1] * 60 + parts[2]
        except Exception:
            pass
        return 0

    i = 0
    # Dopasowanie ciągów jak "0:03", "00:03", "1:02:03"
    ts_regex = r'^(\d{1,2}:)?\d{1,2}:\d{2}$'
    
    while i < len(lines):
        line = lines[i]
        if re.match(ts_regex, line):
            ts = ts_to_secs(line)
            text_parts = []
            i += 1
            while i < len(lines) and not re.match(ts_regex, lines[i]):
                text_parts.append(lines[i])
                i += 1
            text = " ".join(text_parts).strip()
            if text:
                temp_entries.append((ts, text))
        else:
            # Sprawdzenie znacznika w linii np. "0:03 Hello there"
            match = re.match(r'^([0-9\:]+)\s+(.*)$', line)
            first_word = line.split()[0] if line.split() else ""
            if match and re.match(ts_regex, first_word):
                ts = ts_to_secs(first_word)
                text = match.group(2).strip()
                temp_entries.append((ts, text))
                i += 1
            else:
                if temp_entries:
                    prev_ts, prev_text = temp_entries[-1]
                    temp_entries[-1] = (prev_ts, prev_text + " " + line)
                i += 1
                
    temp_entries.sort(key=lambda x: x[0])
    parsed = []
    for idx, (ts, text) in enumerate(temp_entries):
        start = float(ts)
        if idx < len(temp_entries) - 1:
            end = float(temp_entries[idx+1][0])
        else:
            end = start + 4.0
            
        if end <= start:
            end = start + 2.0
            
        parsed.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "text": text
        })
        
    return parsed




@app.route("/api/media/transcript", methods=['GET'])
def get_youtube_transcript():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    sub = get_user_subscription(user_email)
    if not sub.get("can_access_media"):
        return jsonify({
            "error": "PAYWALL_REQUIRED",
            "feature": "media",
            "message": "Moduł Media Buddy (analiza i nauka z filmami YouTube) jest dostępny w pakiecie Pro i Intensive. Uaktualnij subskrypcję, aby odblokować materiały wideo!"
        }), 403

    video_id = request.args.get("video_id")
    if not video_id:
        return jsonify({"error": "Brak identyfikatora wideo"}), 400

    use_whisper = request.args.get("use_whisper", "true").lower() == "true"

    # Fetch title using oembed API
    video_title = f"Wideo YouTube ({video_id})"
    try:
        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
        response = requests.get(oembed_url, timeout=5)
        if response.ok:
            video_title = response.json().get("title", video_title)
    except Exception as e:
        print(f"Error fetching title for {video_id}: {e}")

    formatted, fetched_title = fetch_youtube_captions_robust(video_id)
    if fetched_title and video_title == f"Wideo YouTube ({video_id})":
        video_title = fetched_title

    if not formatted or not is_english_transcript(formatted):
        return jsonify({
            "error": "Nie udało się pobrać angielskiej transkrypcji dla tego filmu. Upewnij się, że film posiada napisy w języku angielskim na YouTube."
        }), 404

    try:
        aggregated = semantic_group_transcript(formatted)
        return jsonify({
            "video_id": video_id,
            "title": video_title,
            "transcript": aggregated
        })
    except Exception as group_err:
        print(f"Error semantic grouping transcript: {group_err}")
        return jsonify({
            "video_id": video_id,
            "title": video_title,
            "transcript": aggregate_transcript(formatted)
        })


def extract_youtube_id(url_or_id):
    if not url_or_id:
        return ""
    url_or_id = str(url_or_id).strip()
    if len(url_or_id) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', url_or_id):
        return url_or_id
    patterns = [
        r'(?:https?:\/\/)?(?:www\.)?youtu\.be\/([a-zA-Z0-9_-]{11})',
        r'(?:https?:\/\/)?(?:www\.)?youtube\.com\/watch\?v=([a-zA-Z0-9_-]{11})',
        r'(?:https?:\/\/)?(?:www\.)?youtube\.com\/shorts\/([a-zA-Z0-9_-]{11})',
        r'(?:https?:\/\/)?(?:www\.)?youtube\.com\/embed\/([a-zA-Z0-9_-]{11})',
        r'(?:https?:\/\/)?(?:www\.)?youtube\.com\/v\/([a-zA-Z0-9_-]{11})',
        r'[?&]v=([a-zA-Z0-9_-]{11})'
    ]
    for p in patterns:
        m = re.search(p, url_or_id)
        if m:
            return m.group(1)
    return ""


def transcribe_youtube_audio_ai(video_id, user_email=None):
    """
    Pobiera najlżejszą ścieżkę audio z YouTube (format low-bitrate m4a/opus)
    i transkrybuje ją za pomocą Groq Whisper (jeśli dostępny klucz) lub Google Gemini Flash Audio.
    Zwraca (formatted_segments, video_title, engine_name).
    Wbudowane zabezpieczenia:
    - Limit długości: max 15 minut (900 sekund)
    - Bezpieczne usuwanie pliku tymczasowego
    - Obsługa wyłącznie Groq i Gemini
    """
    import tempfile
    import os
    import base64
    import requests
    import json
    import yt_dlp

    # 1. Sprawdzenie metadanych i długości filmu (zabezpieczenie kosztowe)
    video_title = None
    duration = 0
    try:
        oe_res = requests.get(f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json", timeout=4)
        if oe_res.ok:
            video_title = oe_res.json().get("title")
    except Exception:
        pass

    try:
        ydl_info_opts = {
            'skip_download': True,
            'quiet': True,
            'no_warnings': True,
            'extractor_args': {'youtube': {'player_client': ['android', 'ios']}}
        }
        with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            if info:
                video_title = video_title or info.get("title")
                duration = info.get("duration") or 0
    except Exception as info_err:
        print(f"Info extract warning dla {video_id}: {info_err}", flush=True)

    video_title = video_title or f"Wideo YouTube ({video_id})"

    if duration > 900:  # 15 minut max
        minutes = round(duration / 60)
        raise ValueError(f"DURATION_EXCEEDED: Ten film trwa {minutes} min. Ze względów wydajnościowych transkrypcja AI ze ścieżki audio jest ograniczona do materiałów o długości do 15 minut.")

    # 2. Pobranie niskowagowego strumienia audio
    temp_dir = tempfile.gettempdir()
    out_tmpl = os.path.join(temp_dir, f"speakling_ai_{video_id}.%(ext)s")
    ydl_dl_opts = {
        'format': 'ba[abr<=64]/worstaudio[ext=m4a]/18/worst',
        'outtmpl': out_tmpl,
        'quiet': True,
        'no_warnings': True,
        'extractor_args': {'youtube': {'player_client': ['android', 'ios']}}
    }

    audio_path = None
    converted_audio = None
    segments_out = []
    engine_used = ""

    try:
        with yt_dlp.YoutubeDL(ydl_dl_opts) as ydl:
            dl_info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
            audio_path = ydl.prepare_filename(dl_info)

        if not audio_path or not os.path.exists(audio_path):
            raise RuntimeError("Nie udało się pobrać pliku audio z YouTube.")

        file_size = os.path.getsize(audio_path)
        print(f"Pobrano audio dla {video_id}: {file_size} bajtów ({audio_path})", flush=True)

        audio_to_transcribe = audio_path
        # Jeśli ffmpeg jest dostępny, konwertujemy do czystego, lekkiego mono MP3 (16kHz, 48k)
        try:
            import subprocess
            clean_mp3 = os.path.join(temp_dir, f"speakling_clean_{video_id}.mp3")
            conv = subprocess.run(
                ["ffmpeg", "-y", "-i", audio_path, "-vn", "-acodec", "libmp3lame", "-ac", "1", "-ar", "16000", "-b:a", "48k", clean_mp3],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=35
            )
            if conv.returncode == 0 and os.path.exists(clean_mp3) and os.path.getsize(clean_mp3) > 0:
                converted_audio = clean_mp3
                audio_to_transcribe = converted_audio
                print(f"Przekonwertowano audio do mono MP3: {os.path.getsize(clean_mp3)} bajtów", flush=True)
        except Exception as conv_e:
            print(f"ffmpeg conversion note: {conv_e}", flush=True)

        # 3. Google Gemini Flash Audio (wyłączny silnik transkrypcji AI — usunięto zewnętrzny Groq Whisper)
        gemini_key = GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
        if not segments_out and gemini_key:
            try:
                print(f"Rozpoczynam transkrypcję Google Gemini Flash Audio dla {video_id}...", flush=True)
                with open(audio_to_transcribe, "rb") as af:
                    audio_bytes = af.read()

                audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
                ext = os.path.splitext(audio_to_transcribe)[1].lower().replace('.', '')
                mime = "audio/mp4" if ext in ("m4a", "mp4") else "audio/mpeg" if ext == "mp3" else f"audio/{ext}"

                prompt = (
                    "You are a professional audio transcriber. Listen carefully to the entire audio file. "
                    "Transcribe all English speech verbatim into chronological sentence segments with accurate start and end timestamps in seconds. "
                    "Output ONLY valid JSON matching this schema: "
                    '[{"start": 0.0, "end": 2.5, "text": "First sentence."}]'
                )

                for g_model in ["gemini-3.5-flash", "gemini-flash-lite-latest"]:
                    try:
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{g_model}:generateContent?key={gemini_key}"
                        payload = {
                            "contents": [{
                                "parts": [
                                    {"inline_data": {"mime_type": mime, "data": audio_b64}},
                                    {"text": prompt}
                                ]
                            }],
                            "generationConfig": {
                                "temperature": 0.1,
                                "response_mime_type": "application/json"
                            }
                        }
                        resp = requests.post(url, json=payload, timeout=90)
                        if resp.ok:
                            data = resp.json()
                            cand_text = ""
                            for cand in data.get("candidates", [])[:1]:
                                for part in (cand.get("content") or {}).get("parts", []):
                                    cand_text += part.get("text") or ""
                            if cand_text:
                                parsed = json.loads(cand_text.strip())
                                if isinstance(parsed, dict) and "segments" in parsed:
                                    parsed = parsed["segments"]
                                if isinstance(parsed, list) and len(parsed) > 0:
                                    for item in parsed:
                                        if isinstance(item, dict) and item.get("text"):
                                            segments_out.append({
                                                "start": round(float(item.get("start", 0)), 2),
                                                "end": round(float(item.get("end", 0)), 2),
                                                "text": item.get("text", "").strip()
                                            })
                                    if segments_out:
                                        engine_used = f"gemini_{g_model}"
                                        print(f"Gemini ({g_model}) wygenerował {len(segments_out)} segmentów dla {video_id}", flush=True)
                                        break
                    except Exception as m_err:
                        print(f"Gemini {g_model} exception: {m_err}", flush=True)
            except Exception as gem_err:
                print(f"Błąd Gemini Audio: {gem_err}", flush=True)

        return segments_out, video_title, engine_used

    finally:
        for p in [audio_path, converted_audio]:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                    print(f"Usunięto tymczasowy plik: {p}", flush=True)
                except Exception as rm_e:
                    print(f"Błąd usuwania pliku {p}: {rm_e}", flush=True)


@app.route("/api/media/subtitles/extract", methods=['GET', 'POST'])
def extract_subtitles_endpoint():
    user_email = get_user_email_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    sub = get_user_subscription(user_email)
    if not is_admin(user_email) and not sub.get("can_access_media"):
        return jsonify({
            "error": "PAYWALL_REQUIRED",
            "feature": "media",
            "message": "Narzędzie Subtitle Studio jest dostępne w pakiecie Pro i Intensive. Uaktualnij subskrypcję, aby pobierać napisy z filmów!"
        }), 403

    req_data = request.get_json(silent=True) or {}
    url_input = req_data.get("url") or request.args.get("url") or req_data.get("video_id") or request.args.get("video_id")
    video_id = extract_youtube_id(url_input)
    if not video_id:
        return jsonify({"error": "Nieprawidłowy adres URL lub ID filmu YouTube."}), 400

    # 1. Trwały Cache Firestore (0 kosztów, czas < 100ms) - weryfikujemy, czy zapisane napisy są po angielsku
    if db:
        try:
            cached_doc = db.collection('youtube_transcripts_cache').document(video_id).get()
            if cached_doc.exists:
                cached_data = cached_doc.to_dict() or {}
                cached_segs = cached_data.get("segments") or []
                if cached_segs and len(cached_segs) > 0:
                    if is_english_transcript(cached_segs):
                        print(f"extract_subtitles_endpoint: Zwracam angielskie napisy z pamięci podręcznej Firestore dla {video_id}", flush=True)
                        cached_data["from_cache"] = True
                        return jsonify(cached_data), 200
                    else:
                        print(f"extract_subtitles_endpoint: Usuwam nieangielskie napisy z cache Firestore dla {video_id}", flush=True)
                        db.collection('youtube_transcripts_cache').document(video_id).delete()
        except Exception as cache_err:
            print(f"Błąd sprawdzania cache dla {video_id}: {cache_err}", flush=True)

    video_title = f"Wideo YouTube ({video_id})"
    try:
        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
        res = requests.get(oembed_url, timeout=5)
        if res.ok:
            video_title = res.json().get("title", video_title)
    except Exception as e:
        print(f"Error fetching title for {video_id}: {e}")

    # 2. Próba pobrania istniejących angielskich napisów z YouTube (darmowe)
    formatted, fetched_title = fetch_youtube_captions_robust(video_id)
    if formatted and not is_english_transcript(formatted):
        formatted = None
    source_type = "youtube_captions"
    if fetched_title and video_title == f"Wideo YouTube ({video_id})":
        video_title = fetched_title

    # 3. Jeśli brak napisów na YouTube -> Generowanie AI ze ścieżki audio (tylko Groq / Gemini)
    if not formatted:
        # Rate Limiting i ochrona kosztów: max 10 transkrypcji AI dziennie na użytkownika (admin 100)
        today_str = datetime.utcnow().strftime("%Y-%m-%d")
        daily_limit = 100 if is_admin(user_email) else 10
        usage_ref = None
        current_ai_count = 0
        if db:
            try:
                usage_ref = db.collection('user_daily_ai_transcriptions').document(f"{user_email}_{today_str}")
                usage_doc = usage_ref.get()
                if usage_doc.exists:
                    current_ai_count = usage_doc.to_dict().get("count", 0)
                if current_ai_count >= daily_limit:
                    return jsonify({
                        "error": f"Wykorzystano dzienny limit transkrypcji AI ze ścieżki audio ({daily_limit} filmów/dzień). Możesz nadal bez ograniczeń korzystać z filmów z gotowymi napisami na YouTube lub z własnych plików .srt."
                    }), 429
            except Exception as ul_err:
                print(f"Błąd sprawdzania limitu dziennego: {ul_err}", flush=True)

        try:
            print(f"Brak napisów na YouTube dla {video_id}. Uruchamiam generowanie AI ze ścieżki audio...", flush=True)
            ai_segments, ai_title, engine = transcribe_youtube_audio_ai(video_id, user_email=user_email)
            if ai_segments and is_english_transcript(ai_segments):
                formatted = ai_segments
                source_type = f"ai_audio_{engine}"
                if ai_title:
                    video_title = ai_title

                # Zwiększenie licznika dziennego
                if db and usage_ref:
                    try:
                        usage_ref.set({"count": current_ai_count + 1, "last_used": datetime.utcnow().isoformat()}, merge=True)
                    except Exception as inc_e:
                        print(f"Błąd inkrementacji limitu: {inc_e}", flush=True)
        except ValueError as val_err:
            clean_msg = str(val_err).replace("DURATION_EXCEEDED: ", "")
            return jsonify({"error": clean_msg}), 400
        except Exception as ai_err:
            print(f"Błąd transkrypcji AI dla {video_id}: {ai_err}", flush=True)

    if not formatted or not is_english_transcript(formatted):
        return jsonify({
            "error": "Ten film nie posiada angielskich napisów na YouTube i nie udało się wygenerować angielskiej transkrypcji ze ścieżki dźwiękowej. Możesz wkleić lub wgrać własny angielski plik .srt."
        }), 404

    try:
        aggregated = semantic_group_transcript(formatted)
    except Exception:
        aggregated = aggregate_transcript(formatted)

    total_duration = aggregated[-1]["end"] if aggregated else 0
    total_words = sum(len(s.get("text", "").split()) for s in aggregated)
    words_per_min = round((total_words / (total_duration / 60))) if total_duration > 0 else 0

    response_payload = {
        "video_id": video_id,
        "youtube_url": f"https://www.youtube.com/watch?v={video_id}",
        "title": video_title,
        "raw_segments": formatted,
        "segments": aggregated,
        "source": source_type,
        "stats": {
            "sentence_count": len(aggregated),
            "word_count": total_words,
            "duration": total_duration,
            "words_per_minute": words_per_min
        }
    }

    # Zapis do trwałego cache Firestore, aby każde kolejne odtworzenie filmu kosztowało 0 zł
    if db:
        try:
            db.collection('youtube_transcripts_cache').document(video_id).set(response_payload)
            print(f"Zapisano transkrypcję do cache Firestore dla {video_id}", flush=True)
        except Exception as cache_save_err:
            print(f"Błąd zapisu do cache Firestore: {cache_save_err}", flush=True)

    return jsonify(response_payload), 200


@app.route("/api/media/subtitles/refine-ai", methods=['POST'])
def refine_subtitles_ai():
    user_email = get_user_email_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    sub = get_user_subscription(user_email)
    if not is_admin(user_email) and not sub.get("can_access_media"):
        return jsonify({"error": "PAYWALL_REQUIRED", "message": "Funkcja dostępna w planie Pro/Intensive"}), 403

    req_data = request.get_json(silent=True) or {}
    segments = req_data.get("segments") or []
    if not segments:
        return jsonify({"error": "Brak segmentów do przetworzenia."}), 400

    if not is_english_transcript(segments):
        return jsonify({"error": "Wykryto napisy w języku innym niż angielski. Przetwarzanie AI obsługuje wyłącznie angielskie napisy."}), 400

    segments_to_process = segments[:150]

    system_prompt = (
        "You are an expert English subtitle master and linguist.\n"
        "You will receive an array of consecutive audio transcript segments with start and end times from a video.\n"
        "Your task is to fix punctuation (periods, commas, question marks, apostrophes), capitalization, and logical sentence division.\n\n"
        "STRICT RULES:\n"
        "1. DO NOT change or hallucinate spoken words. Keep the exact words spoken by the speaker.\n"
        "2. Fix capitalization, sentence-ending punctuation (., ?, !), and commas.\n"
        "3. Every output segment must represent a complete, logical English sentence or thought.\n"
        "4. Keep the 'start' timestamp of the first word and 'end' timestamp of the last word in each sentence.\n"
        "5. Output ONLY valid JSON: [{\"start\": float, \"end\": float, \"text\": string}]."
    )

    user_prompt = f"Transcript segments to refine:\n{json.dumps(segments_to_process, ensure_ascii=False)}"

    try:
        response = track_chat_completion(
            user_email=user_email,
            feature="subtitles_refine_ai",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            temperature=0.2
        )
        content = response.choices[0].message.content.strip()
        if content.startswith("```json"):
            content = content[7:]
        elif content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        parsed = json.loads(content)
        if isinstance(parsed, dict) and "segments" in parsed:
            parsed = parsed["segments"]
        if isinstance(parsed, list):
            final_segments = parsed + segments[150:]
            return jsonify({"success": True, "segments": final_segments}), 200
    except Exception as e:
        print(f"Error in refine_subtitles_ai: {e}", flush=True)
        return jsonify({"error": f"Błąd przetwarzania AI: {e}"}), 500

    return jsonify({"error": "Nie udało się przetworzyć napisów przez AI."}), 500

@app.route("/api/media/transcript/debug", methods=['GET'])
def debug_youtube_transcript():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    video_id = request.args.get("video_id", "iJOb9xHggS4")
    
    debug_info = {}
    
    # Check if node is available in the environment
    import shutil
    debug_info["has_node"] = shutil.which("node") is not None
    debug_info["has_nodejs"] = shutil.which("nodejs") is not None
    
    # Test different pytubefix clients
    from pytubefix import YouTube
    clients_to_test = ['WEB', 'MWEB', 'ANDROID', 'ANDROID_MOBILE', 'ANDROID_MUSIC', 'IOS', 'TV', 'WEB_EMBED']
    client_results = {}
    
    for cl in clients_to_test:
        try:
            url = f"https://youtube.com/watch?v={video_id}"
            yt = YouTube(url, client=cl)
            title = yt.title
            captions_list = list(yt.captions.keys())
            client_results[cl] = {
                "success": True,
                "title": title,
                "captions": [str(k) for k in captions_list]
            }
        except Exception as e:
            client_results[cl] = {
                "success": False,
                "error": str(e)
            }
    debug_info["client_results"] = client_results
    
    return jsonify(debug_info)


def get_user_email_from_request():
    # Ufamy wyłącznie zweryfikowanemu tokenowi sesji (X-Session-Token lub Authorization: Bearer)
    return get_user_from_request()


@app.route("/api/media/custom-videos", methods=['GET', 'POST'])
def handle_custom_videos():
    user_email = get_user_email_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    user_email = user_email.strip().lower()

    if request.method == 'GET':
        try:
            docs = db.collection('user_custom_videos').where('user_email', '==', user_email).stream()
            videos = []
            for doc in docs:
                data = doc.to_dict() or {}
                raw_transcript = data.get('transcript') or []
                if raw_transcript and not is_english_transcript(raw_transcript):
                    print(f"handle_custom_videos GET: Oczyszczam nieangielskie napisy dla wideo {data.get('id')}", flush=True)
                    data['transcript'] = []
                    try:
                        db.collection('user_custom_videos').document(doc.id).update({'transcript': []})
                    except Exception:
                        pass
                if 'updated_at' in data and data['updated_at']:
                    if hasattr(data['updated_at'], 'isoformat'):
                        data['updated_at'] = data['updated_at'].isoformat()
                    else:
                        data['updated_at'] = str(data['updated_at'])
                videos.append(data)
            videos.sort(key=lambda v: str(v.get('updated_at') or v.get('created_at') or ''), reverse=True)
            return jsonify({"videos": videos}), 200
        except Exception as e:
            print(f"Błąd pobierania custom_videos: {e}", flush=True)
            return jsonify({"error": str(e)}), 500

    if request.method == 'POST':
        try:
            req_data = request.get_json(silent=True) or {}
            video_id = req_data.get("id")
            if not video_id:
                return jsonify({"error": "Brak video_id"}), 400

            incoming_transcript = req_data.get("transcript") or []
            if incoming_transcript and not is_english_transcript(incoming_transcript):
                print(f"handle_custom_videos POST: Odrzucam zapis nieangielskich napisów dla {video_id}", flush=True)
                incoming_transcript = []

            safe_email = re.sub(r'[^a-zA-Z0-9_.-]', '_', user_email)
            safe_vid = re.sub(r'[^a-zA-Z0-9_.-]', '_', str(video_id))
            doc_id = f"{safe_email}_{safe_vid}"

            now_iso = datetime.utcnow().isoformat() + "Z"
            timestamp_val = firestore.SERVER_TIMESTAMP if ('firestore' in globals() and firestore and hasattr(firestore, 'SERVER_TIMESTAMP')) else now_iso

            video_data = {
                "id": video_id,
                "user_email": user_email,
                "title": req_data.get("title") or f"Wideo {video_id}",
                "youtubeId": req_data.get("youtubeId") or req_data.get("youtube_id"),
                "transcript": incoming_transcript,
                "updated_at": timestamp_val
            }
            db.collection('user_custom_videos').document(doc_id).set(video_data)
            
            response_video = dict(video_data)
            response_video["updated_at"] = now_iso
            return jsonify({"success": True, "video": response_video}), 200
        except Exception as e:
            print(f"Błąd zapisu custom_videos: {e}", flush=True)
            return jsonify({"error": str(e)}), 500


@app.route("/api/media/custom-videos/<path:video_id>", methods=['DELETE'])
def delete_custom_video(video_id):
    user_email = get_user_email_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    user_email = user_email.strip().lower()

    try:
        safe_email = re.sub(r'[^a-zA-Z0-9_.-]', '_', user_email)
        safe_vid = re.sub(r'[^a-zA-Z0-9_.-]', '_', str(video_id))
        doc_id = f"{safe_email}_{safe_vid}"
        db.collection('user_custom_videos').document(doc_id).delete()

        try:
            docs = db.collection('user_custom_videos').where('user_email', '==', user_email).where('id', '==', video_id).stream()
            for doc in docs:
                db.collection('user_custom_videos').document(doc.id).delete()
        except Exception:
            pass

        return jsonify({"success": True}), 200
    except Exception as e:
        print(f"Błąd usuwania custom_video: {e}", flush=True)
        return jsonify({"error": str(e)}), 500


@app.route("/api/media/state", methods=['GET', 'POST'])
def handle_media_user_state():
    user_email = get_user_email_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    user_email = user_email.strip().lower()

    safe_email = re.sub(r'[^a-zA-Z0-9_.-]', '_', user_email)
    doc_id = safe_email

    if request.method == 'GET':
        try:
            doc = db.collection('user_media_state').document(doc_id).get()
            if doc.exists:
                data = doc.to_dict() or {}
                return jsonify({
                    "video_progress": data.get("video_progress") or {},
                    "last_video_id": data.get("last_video_id"),
                    "last_youtube_id": data.get("last_youtube_id")
                }), 200
            else:
                return jsonify({
                    "video_progress": {},
                    "last_video_id": None,
                    "last_youtube_id": None
                }), 200
        except Exception as e:
            print(f"Błąd pobierania media_state: {e}", flush=True)
            return jsonify({"error": str(e)}), 500

    if request.method == 'POST':
        try:
            req_data = request.get_json(silent=True) or {}
            new_progress = req_data.get("video_progress") or {}
            last_vid = req_data.get("last_video_id")
            last_yt = req_data.get("last_youtube_id")

            existing_doc = db.collection('user_media_state').document(doc_id).get()
            merged_progress = {}
            existing_last_vid = None
            existing_last_yt = None
            if existing_doc.exists:
                existing_data = existing_doc.to_dict() or {}
                merged_progress = existing_data.get("video_progress") or {}
                existing_last_vid = existing_data.get("last_video_id")
                existing_last_yt = existing_data.get("last_youtube_id")

            merged_progress.update(new_progress)

            timestamp_val = firestore.SERVER_TIMESTAMP if ('firestore' in globals() and firestore and hasattr(firestore, 'SERVER_TIMESTAMP')) else datetime.utcnow().isoformat()

            state_data = {
                "user_email": user_email,
                "video_progress": merged_progress,
                "last_video_id": last_vid or existing_last_vid,
                "last_youtube_id": last_yt or existing_last_yt,
                "updated_at": timestamp_val
            }
            db.collection('user_media_state').document(doc_id).set(state_data)
            return jsonify({"success": True}), 200
        except Exception as e:
            print(f"Błąd zapisu media_state: {e}", flush=True)
            return jsonify({"error": str(e)}), 500



def parse_story_response(generated_content):
    content = generated_content.strip()
    # Remove markdown code blocks if present
    if content.startswith('```json'):
        content = content[7:]
    elif content.startswith('```'):
        content = content[3:]
    if content.endswith('```'):
        content = content[:-3]
    content = content.strip()

    # 1. Try standard JSON parsing
    try:
        parsed = json.loads(content)
        title = parsed.get("title", "My AI Story").strip()
        story = parsed.get("story", "").strip()
        if title and story:
            return title, story
    except Exception:
        pass

    # 2. Try aggressive Regex parsing (handles truncated JSON from API and unescaped newlines)
    title = "My AI Story"
    title_match = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', content)
    if title_match:
        # Evaluate escaped characters
        try:
            title = json.loads('"' + title_match.group(1) + '"')
        except Exception:
            title = title_match.group(1).replace('\\"', '"').strip()

    # Match from "story": " until the end
    story_match = re.search(r'"story"\s*:\s*"(.*)', content, re.DOTALL)
    if story_match:
        story_raw = story_match.group(1)
        # Remove trailing JSON structures if it wasn't cut off
        story_raw = re.sub(r'"\s*\}?\s*$', '', story_raw)
        
        # Unescape common sequences including the literal \n seen in screenshots
        story_escaped = story_raw.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
        return title, story_escaped.strip()

    # 3. Ultimate Fallback: Just treat it as plain text
    lines = generated_content.split('\n')
    first_line = lines[0].strip()
    if (first_line.startswith("#") or first_line.lower().startswith("title:")) and len(first_line) < 100:
        title = first_line.replace("#", "").replace("title:", "").replace("Title:", "").strip()
        story = "\n".join(lines[1:]).strip()
    else:
        title = "My AI Story"
        story = generated_content.strip()
        
    return title, story


def extract_requested_word_count(text):
    """Wyciąga żądaną minimalną liczbę słów z promptu użytkownika (PL/EN).
    Zwraca krotkę (min_words, aim_words) lub (None, None).
    """
    if not text or not isinstance(text, str):
        return None, None

    normalized = text.lower()
    # Obsługa spacji w zapisie tysięcznym, np. "1 000 słów" -> "1000 słów"
    normalized = re.sub(r'(\d)[\s\u00a0]+(\d{3})\b', r'\1\2', normalized)
    # Obsługa przecinków w zapisie angielskim, np. "1,000 words" -> "1000 words"
    normalized = re.sub(r'(\d),(\d{3})\b', r'\1\2', normalized)

    unit_pattern = r'(?:words?|word-long|sł[oó]w(?:a|o)?|slow(?:a|o)?|wyraz(?:[oó]w|y)?)'
    candidates = []

    # 1) Zakresy np. "500-700 words", "od 500 do 700 słów"
    def _collect_range(match):
        low_val = int(match.group(1))
        high_val = int(match.group(2))
        if 20 <= low_val <= 4000:
            aim = max(low_val, (low_val + high_val) // 2) if high_val >= low_val else low_val
            candidates.append((low_val, min(4500, aim)))
        return " "

    cleaned_for_single = re.sub(
        rf'(\d{{2,4}})\s*(?:-|–|—|to|do)\s*(\d{{2,4}})\s*{unit_pattern}\b',
        _collect_range,
        normalized,
    )

    # 2) Bezpośrednia liczba przed jednostką, np. "600 słów", "800-word", "co najmniej 1000 wyrazów"
    for m in re.finditer(rf'(?:^|[^\d])(\d{{2,4}})\s*-?\s*{unit_pattern}\b', cleaned_for_single):
        val = int(m.group(1))
        if 20 <= val <= 4000:
            candidates.append((val, min(4500, int(val * 1.12) + 20)))

    # 3) Odwrotna kolejność, np. "liczba słów: 600", "word count: 700", "words: 600"
    for m in re.finditer(rf'(?:word\s*count|words|liczba\s+s[łl][oó]w|ilo[śs][ćc]\s+s[łl][oó]w)\s*[:=-]?\s*(\d{{2,4}})\b', cleaned_for_single):
        val = int(m.group(1))
        if 20 <= val <= 4000:
            candidates.append((val, min(4500, int(val * 1.12) + 20)))

    if not candidates:
        return None, None
    return max(candidates, key=lambda pair: pair[0])


@app.route("/api/generate", methods=['POST'])
def generate_text():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    data = request.get_json() or {}
    
    # Backwards compatibility check
    if "prompt" in data and "topics" not in data:
        prompt = data.get("prompt")
        if not prompt:
            return jsonify({"error": "Brak promptu w zapytaniu"}), 400
        try:
            output_data = query_deepseek(prompt)
            generated_content = output_data['choices'][0]['message']['content']
            return jsonify([{"generated_text": generated_content}])
        except (KeyError, IndexError) as e:
            return jsonify({"error": "Nie udało się sparsować odpowiedzi z DeepSeek", "details": str(e)}), 500
        except requests.exceptions.RequestException as e:
            return jsonify({"error": f"Błąd połączenia z DeepSeek API: {str(e)}"}), 500

    topics = data.get("topics", [])
    custom_details = data.get("customDetails", "")
    settings = data.get("settings", {})
    parent_id = data.get("parent_id")

    parts = []
    root_id = parent_id
    next_part_num = 1
    if parent_id:
        try:
            root_doc = db.collection('stories').document(parent_id).get()
            if root_doc.exists:
                root_data = root_doc.to_dict()
                if root_data.get('parent_id'):
                    root_id = root_data['parent_id']
                    root_doc = db.collection('stories').document(root_id).get()
                    if root_doc.exists:
                        root_data = root_doc.to_dict()
                
                parts.append({
                    'id': root_id,
                    'title': root_data.get('title', 'Part 1'),
                    'text': root_data.get('text', ''),
                    'part_number': root_data.get('part_number', 1)
                })

                other_docs = db.collection('stories').where('parent_id', '==', root_id).get()
                for doc in other_docs:
                    doc_data = doc.to_dict()
                    parts.append({
                        'id': doc.id,
                        'title': doc_data.get('title', f"Part {doc_data.get('part_number', 2)}"),
                        'text': doc_data.get('text', ''),
                        'part_number': doc_data.get('part_number', 2)
                    })
                
                parts.sort(key=lambda x: x.get('part_number', 1))
                next_part_num = len(parts) + 1
            else:
                return jsonify({"error": "Nie znaleziono historii nadrzędnej"}), 404
        except Exception as e:
            print("Błąd podczas pobierania części historii:", e)
            return jsonify({"error": f"Błąd bazy danych podczas pobierania części historii: {e}"}), 500

    if not topics and not custom_details.strip() and not parent_id:
        return jsonify({"error": "Brak wybranych tematów lub opisu szczegółów w zapytaniu"}), 400

    # Dynamic prompt construction
    if parent_id and parts:
        system_prompt = (
            "You are an expert English teacher writing custom educational stories or series of articles for learners of English. "
            "You are writing a continuation (the next part/chapter, or the next story/episode in a series) of an existing collection. "
            "Your response MUST be in JSON format with exactly two keys: 'title' and 'story'. "
            "Do NOT write any text before or after the JSON structure. Respond ONLY with valid JSON.\n\n"
            "Example format:\n"
            "{\n"
            "  \"title\": \"Chapter 2: The Mysterious Forest\",\n"
            "  \"story\": \"Alex entered the forest slowly...\"\n"
            "}"
        )
        history_context = ""
        for p in parts:
            history_context += f"\n--- PART {p['part_number']}: {p['title']} ---\n{p['text']}\n"
            
        # Determine if user refined/provided continuation details
        refined_details = custom_details.strip()
        is_empty_or_just_continue = not refined_details or refined_details.lower() in [
            "continue", "kontynuuj", "kontynuuj.", "continue.", "kontynuuj!", "continue!"
        ]
        
        orig_topics = root_data.get('topics', [])
        orig_details = root_data.get('custom_details', '')
        
        user_prompt = f"Here is the story/series so far:\n{history_context}\n\n"
        user_prompt += f"Write the next part (Part {next_part_num}) of this story/series.\n"
        
        # Always tell the model the original context of the story
        if orig_topics or orig_details.strip():
            user_prompt += "Original story theme/context:\n"
            if orig_topics:
                user_prompt += f"- Original topics: {', '.join(orig_topics)}\n"
            if orig_details.strip():
                user_prompt += f"- Original details: {orig_details}\n"
            user_prompt += "\n"
            
        # If user did refine, we emphasize the refinement
        if topics or (refined_details and not is_empty_or_just_continue):
            user_prompt += "For this continuation, incorporate these new refined details/directions:\n"
            if topics:
                user_prompt += f"- New topics: {', '.join(topics)}\n"
            if refined_details and not is_empty_or_just_continue:
                user_prompt += f"- Refinement details: \"{refined_details}\"\n"
        elif orig_topics or orig_details.strip():
            user_prompt += "Continue the story/series naturally following the original topics and details listed above.\n"
        else:
            user_prompt += (
                "No original prompt or topics were provided for this text (it may be a pasted external text). "
                "Carefully read the provided history above. You MUST continue it seamlessly, maintaining the EXACT SAME characters (if any exist in the text), "
                "the EXACT SAME setting, tone, and subject matter. Do not change the topic. "
                "Continue EXACTLY according to the guidelines entered in the form input (if any are provided) before creating this continuation.\n"
            )

        is_multi_part = root_data.get('multi_part') or settings.get('multi_part')
        if is_multi_part:
            user_prompt += (
                "\nIMPORTANT - MULTI-PART CONTINUATION:\n"
                "- This is a continuation of a multi-part story/serial. The parts should flow together seamlessly to make one long narrative.\n"
                "- Carefully analyze all previous parts in history. You MUST maintain strict narrative consistency, character names, personalities, background details, tone, and prose style.\n"
                "- Continue the story directly and seamlessly from the very last line of the previous part. Do NOT repeat introductions or summarize what already happened.\n"
                "- Do NOT resolve the entire plot yet unless the user prompt explicitly requests a final ending/conclusion. Keep the story advancing with appropriate tension and end on a natural scene boundary, cliffhanger, or hook.\n"
            )

        # Explicit instructions on following the continuation style defined by the user
        user_prompt += (
            "\nNote on Continuation Behavior:\n"
            "Carefully analyze if the original details or refinement details ask for a change of subject, "
            "different characters, or different brands in subsequent parts (e.g., 'in the continuation there should be other histories of random global brands'). "
            "If so, do NOT continue the previous part's story/brand. Instead, generate a completely new educational story/episode "
            "about a different brand/subject as requested for Part/Episode {next_part_num}, keeping the same language and teaching level.\n"
        ).format(next_part_num=next_part_num)
    else:
        system_prompt = (
            "You are an expert English teacher writing custom educational stories for learners of English. "
            "Your response MUST be in JSON format with exactly two keys: 'title' and 'story'. "
            "Do NOT write any text before or after the JSON structure. Respond ONLY with valid JSON.\n\n"
            "Example format:\n"
            "{\n"
            "  \"title\": \"The Secret of the Clockwork Owl\",\n"
            "  \"story\": \"Professor Albert was an old scientist...\"\n"
            "}"
        )
        user_prompt = ""
        if topics:
            user_prompt += f"Write an educational English story combining these topics: {', '.join(topics)}.\n"
        else:
            user_prompt += "Write an educational English story.\n"
        if custom_details.strip():
            user_prompt += f"Additionally, incorporate these details: \"{custom_details}\"\n"
        if settings.get("multi_part"):
            user_prompt += (
                "\nIMPORTANT - MULTI-PART STORY (PART 1):\n"
                "- This is the FIRST PART of a multi-part story/serial. Do NOT write a complete story or resolve the plot/conflict.\n"
                "- Setup the characters, setting, and the primary conflict. Introduce the premise and end this first part on a cliffhanger, hook, or a natural continuation point. It should feel like Chapter 1 of a book.\n"
            )

    # Scoping Level
    explicit_cefr = (
        settings.get("level") 
        or settings.get("cefr_level") 
        or data.get("level") 
        or data.get("cefr_level")
    )
    level = settings.get("language_level", "medium")
    if explicit_cefr:
        cefr_clean = str(explicit_cefr).upper().strip()
        user_prompt += f"Target CEFR Language Level: {cefr_clean}. Ensure vocabulary, grammar, and sentence complexity strictly correspond to CEFR level {cefr_clean}.\n"
    elif level == "simple":
        user_prompt += "Language level: Simple. Use very basic vocabulary (A1-A2 level), short sentences, and simple grammar. Avoid complex structures.\n"
    elif level == "advanced":
        user_prompt += "Language level: Advanced. Use rich vocabulary, idioms, complex sentence structures (C1-C2 level), and advanced expressions.\n"
    else:
        user_prompt += "Language level: Intermediate. Use standard everyday vocabulary, phrasal verbs, and moderate sentence structures (B1-B2 level).\n"

    # Scoping Length (user-specified word count in prompt overrides default dropdown length)
    requested_min_words, requested_aim_words = extract_requested_word_count(custom_details)
    if requested_min_words:
        user_prompt += (
            f"\nCRITICAL WORD COUNT REQUIREMENT:\n"
            f"- The user explicitly requested AT LEAST {requested_min_words} words.\n"
            f"- The English 'story' field MUST contain AT LEAST {requested_min_words} words "
            f"(aim for roughly {requested_min_words} to {requested_aim_words} words).\n"
            f"- Do NOT summarize or end prematurely. Develop full scenes, vivid descriptions, dialogue, and narrative depth.\n"
        )
    else:
        length = settings.get("length", "medium")
        if length == "short":
            user_prompt += "Length: Short (about 120-150 words).\n"
        elif length == "long":
            user_prompt += "Length: Long (about 400-500 words).\n"
        else:
            user_prompt += "Length: Medium (about 250-300 words).\n"

    # Factuality
    if settings.get("is_factual"):
        user_prompt += "Factuality: The story must be educational and based entirely on real-world history, science, geography, or real facts. Avoid fictional elements.\n"
    else:
        user_prompt += "Factuality: The story should be a fictional, creative story.\n"

    # Protagonist Name
    protagonist = settings.get("protagonist", "").strip()
    if protagonist:
        user_prompt += f"Protagonist name: The main character MUST be named '{protagonist}'.\n"

    # Genre
    genre = settings.get("genre", "adventure")
    user_prompt += f"Genre/Tone: Write in a {genre} style.\n"

    # Grammar focus
    focus = settings.get("focus_area", "none")
    if focus == "phrasal_verbs":
        user_prompt += "Focus: Incorporate and highlight at least 5 common English phrasal verbs.\n"
    elif focus == "idioms":
        user_prompt += "Focus: Incorporate and highlight at least 3 useful English idioms.\n"
    elif focus == "past_tenses":
        user_prompt += "Focus: Focus heavily on past tenses (Past Simple, Past Continuous, Past Perfect).\n"
    elif focus == "business":
        user_prompt += "Focus: Use business and professional terminology.\n"

    # Popular Science Settings
    if settings.get("is_popular_science"):
        user_prompt += "Style/Genre: Write in the style of an engaging popular science article or educational essay, similar to cognitive psychology or communication science stories (e.g. Curse of Knowledge, Ostrich Effect).\n"
        user_prompt += "Format & Structure:\n"
        user_prompt += "- Provide a catchy, double-barreled title (e.g., 'The Curse of Knowledge: The Paradox of Expertise').\n"
        user_prompt += "- Use an intellectual, sophisticated, yet accessible and highly engaging tone.\n"
        user_prompt += "- Integrate B2-C1 level professional and scientific terms (like cognitive bias, executive presence, default settings, linguistic framework, agility).\n"
        
        bias_enabled = settings.get("scientific_bias")
        comm_enabled = settings.get("scientific_communication")
        lang_enabled = settings.get("scientific_language_link")
        
        if not (bias_enabled or comm_enabled or lang_enabled):
            bias_enabled = True
            comm_enabled = True
            lang_enabled = True

        if bias_enabled:
            user_prompt += "- Incorporate and explain a specific cognitive bias or psychological phenomenon (e.g. Curse of Knowledge, Ostrich Effect, Dunning-Kruger, confirmation bias).\n"
        if comm_enabled:
            user_prompt += "- Focus the text on professional communication barriers, the paradox of expertise, or explaining complex technical terms to different audiences.\n"
        if lang_enabled:
            user_prompt += "- Connect the scientific concept directly to language acquisition challenges, fluency development, and the adaptability/agility needed to translate and simplify concepts.\n"

    try:
        generation_max_tokens = 2500
        if requested_min_words:
            generation_max_tokens = max(2500, min(8000, int(requested_aim_words * 2.2) + 800))

        output_data = query_deepseek_with_system(system_prompt, user_prompt, max_tokens=generation_max_tokens)
        generated_content = output_data['choices'][0]['message']['content'].strip()

        title, story_text = parse_story_response(generated_content)

        # Verify & enforce minimum word count if user explicitly specified one in the prompt
        if requested_min_words:
            max_expansions = 3
            for attempt in range(max_expansions):
                current_word_count = len(story_text.split())
                if current_word_count >= requested_min_words:
                    break
                missing_words = requested_min_words - current_word_count
                target_addition = max(80, missing_words + 75)
                print(
                    f"[WordCountEnforcement] Story has {current_word_count} words (< {requested_min_words}). "
                    f"Expanding by ~{target_addition} words (attempt {attempt + 1}/{max_expansions})...",
                    flush=True,
                )
                expand_system = (
                    "You are an expert English teacher seamlessly expanding an educational story. "
                    "Respond ONLY with valid JSON containing a single key: 'continuation'. "
                    "Do NOT include markdown code blocks or any text outside the JSON object."
                )
                level_hint = f" at CEFR level {str(explicit_cefr).upper().strip()}" if explicit_cefr else ""
                expand_user = (
                    f"Existing English story ({current_word_count} words):\n\n"
                    f"{story_text}\n\n"
                    f"REQUIREMENT: The story MUST be at least {requested_min_words} words long in total, "
                    f"so at least {missing_words} additional words are needed.\n"
                    f"Write a seamless continuation / next scene of AT LEAST {target_addition} words{level_hint} "
                    f"that continues naturally after the final paragraph above without repeating anything already told. "
                    f"Respond with JSON: {{\"continuation\": \"...\"}}"
                )
                exp_max_tokens = max(1800, min(6000, int(target_addition * 2.2) + 500))
                exp_out = query_deepseek_with_system(expand_system, expand_user, max_tokens=exp_max_tokens)
                exp_raw = exp_out['choices'][0]['message']['content'].strip()
                cleaned_exp = re.sub(r'^```(?:json)?\s*|\s*```$', '', exp_raw, flags=re.IGNORECASE).strip()
                extra_text = ""
                try:
                    parsed_exp = json.loads(cleaned_exp)
                    extra_text = (parsed_exp.get("continuation") or parsed_exp.get("story") or "").strip()
                except Exception:
                    m_cont = re.search(r'"continuation"\s*:\s*"(.*)', cleaned_exp, re.DOTALL)
                    if m_cont:
                        extra_text = re.sub(r'"\s*\}?\s*$', '', m_cont.group(1)).replace('\\n', '\n').replace('\\"', '"').strip()
                    elif not cleaned_exp.startswith('{'):
                        extra_text = cleaned_exp
                if extra_text and len(extra_text.split()) >= 15:
                    story_text = story_text.rstrip() + "\n\n" + extra_text
                else:
                    break

        # Zapisz wygenerowaną historię do Firestore
        text_hash = hashlib.sha256(story_text.encode('utf-8')).hexdigest()
        stories_ref = db.collection('stories')
        
        # Sprawdź czy identyczna historia już istnieje
        existing_stories = stories_ref.where('user_email', '==', user_email).where('text_hash', '==', text_hash).limit(1).get()
        story_id = None
        existing_doc_data = None
        for doc in existing_stories:
            story_id = doc.id
            existing_doc_data = doc.to_dict()
            
        if not story_id:
            requested_lvl = (
                explicit_cefr 
                or (
                    "A2" if level == "simple" 
                    else "C1" if level == "advanced" 
                    else "B2" if level == "medium" 
                    else None
                )
            )
            story_lvl = (str(requested_lvl).upper().strip() if requested_lvl else None) or analyze_cefr_level(story_text, title)

            story_category = settings.get('category') or data.get('category')
            if not topics and story_category:
                topics = [story_category]
            elif topics and not story_category:
                story_category = topics[0]

            new_story_data = {
                'user_email': user_email,
                'title': title,
                'text': story_text,
                'text_hash': text_hash,
                'level': story_lvl,
                'cefr_level': story_lvl,
                'category': story_category or (topics[0] if topics else 'General'),
                'read_progress': 0,
                'timestamp': firestore.SERVER_TIMESTAMP
            }
            if parent_id:
                new_story_data['parent_id'] = root_id
                new_story_data['part_number'] = next_part_num
                new_story_data['multi_part'] = root_data.get('multi_part', False)
                if topics:
                    new_story_data['topics'] = topics
                if custom_details.strip():
                    new_story_data['custom_details'] = custom_details
            else:
                new_story_data['part_number'] = 1
                new_story_data['topics'] = topics or []
                new_story_data['custom_details'] = custom_details
                new_story_data['multi_part'] = settings.get('multi_part', False)

            doc_ref = stories_ref.add(new_story_data)
            story_id = doc_ref[1].id

        res_level = (new_story_data.get('level') if 'new_story_data' in locals() else (existing_doc_data.get('level') if existing_doc_data else (explicit_cefr or "B2")))
        res_cefr = (new_story_data.get('cefr_level') if 'new_story_data' in locals() else (existing_doc_data.get('cefr_level') if existing_doc_data else res_level))
        res_cat = (new_story_data.get('category') if 'new_story_data' in locals() else (existing_doc_data.get('category') if existing_doc_data else (topics[0] if topics else 'General')))
        res_topics = (new_story_data.get('topics') if 'new_story_data' in locals() else (existing_doc_data.get('topics') if existing_doc_data else (topics or [])))

        return jsonify([{
            "generated_text": story_text,
            "title": title,
            "story_id": story_id,
            "level": res_level,
            "cefr_level": res_cefr,
            "category": res_cat,
            "topics": res_topics
        }])
    except (KeyError, IndexError) as e:
        return jsonify({"error": "Nie udało się sparsować odpowiedzi z AI", "details": str(e)}), 500
    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Błąd połączenia z API: {str(e)}"}), 500
    except Exception as e:
        print(f"Błąd generowania tekstu: {e}", flush=True)
        return jsonify({"error": f"Wystąpił błąd podczas generowania opowiadania: {str(e)}"}), 500


@app.route("/api/generate-default", methods=['POST'])
def generate_default_text():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    system_prompt = (
        "You are an expert English teacher writing custom educational texts for learners of English. "
        "Your response MUST be in JSON format with exactly two keys: 'title' and 'story'. "
        "Do NOT write any text before or after the JSON structure. Respond ONLY with valid JSON.\n\n"
        "CRITICAL AND MANDATORY RULE FOR SECTION 2:\n"
        "In Section 2, you MUST NOT summarize, shorten, simplify, or write new sentences. "
        "The English phrases inside parentheses in Section 2 Paragraph 1 MUST be taken word-for-word from the exact sentences of Section 1 Paragraph 1, without skipping or changing any words. "
        "And the English phrases inside parentheses in Section 2 Paragraph 2 MUST be taken word-for-word from the exact sentences of Section 1 Paragraph 2, without skipping or changing any words.\n\n"
        "Example format:\n"
        "{\n"
        "  \"title\": \"Mindfulness in the Workplace: Focus and Well-being\",\n"
        "  \"story\": \"Section 1\\nMindfulness is more than just a buzzword; it is a powerful tool that can significantly enhance productivity and well-being in the workplace. By adopting mindfulness practices, individuals can improve their focus, reduce stress, and foster a more collaborative environment.\\n\\nIn addition to personal benefits, cultivating a culture of mindfulness can positively impact team dynamics and organizational health. When employees practice mindfulness, they develop greater emotional intelligence and empathy, leading to improved communication.\\n\\nPolish Translation\\nMindfulness to coś więcej niż modne hasło; to potężne narzędzie, które może znacznie poprawić produktywność i dobrostan w miejscu pracy. Przyjmując praktyki uważności, osoby mogą poprawić swoją koncentrację, zredukować stres i sprzyjać bardziej współpracującemu środowisku.\\n\\nOprócz korzyści indywidualnych, kultywowanie kultury uważności może pozytywnie wpływać na dynamikę zespołu i zdrowie organizacyjne. Kiedy pracownicy praktykują mindfulness, rozwijają większą inteligencję emocjonalną i empatię, co prowadzi do lepszej komunikacji.\\n\\nSection 2\\nParagraph 1\\nMindfulness to coś więcej niż modne hasło (Mindfulness is more than just a buzzword); to potężne narzędzie (it is a powerful tool), które może znacznie poprawić produktywność i dobrostan w miejscu pracy (that can significantly enhance productivity and well-being in the workplace). Przyjmując praktyki uważności (By adopting mindfulness practices), osoby mogą poprawić swoją koncentrację (individuals can improve their focus), zredukować stres (reduce stress), i sprzyjać bardziej współpracującemu środowisku (and foster a more collaborative environment).\\n\\nParagraph 2\\nOprócz korzyści indywidualnych (In addition to personal benefits), kultywowanie kultury uważności (cultivating a culture of mindfulness) może pozytywnie wpływać na dynamikę zespołu i zdrowie organizacyjne (can positively impact team dynamics and organizational health). Kiedy pracownicy praktykują mindfulness (When employees practice mindfulness), rozwijają większą inteligencję emocjonalną i empatię (they develop greater emotional intelligence and empathy), co prowadzi do lepszej komunikacji (leading to improved communication).\"\n"
        "}"
    )

    user_prompt = (
        "Pick a random interesting topic related to productivity, career development, personal growth, psychology, cognitive science, technology, communication, or healthy workspace habits. "
        "Write a high-quality educational bilingual reading lesson on this topic. "
        "Follow these formatting rules strictly in the 'story' string:\n"
        "1. Start with the header 'Section 1' followed by exactly 2 engaging, professional, rich paragraphs in English (B2-C1 level) explaining the topic and its importance.\n"
        "2. Next, write the header 'Polish Translation' followed by the full Polish translation of those 2 paragraphs, matching them paragraph-for-paragraph.\n"
        "3. Next, write the header 'Section 2' followed by details for Paragraph 1 and Paragraph 2:\n"
        "   - Write 'Paragraph 1' on its own line.\n"
        "   - CRITICAL REQUIREMENT FOR PARAGRAPH 1: You MUST take the EXACT SAME English sentences from Section 1 Paragraph 1 word-for-word. Do NOT summarize, shorten, simplify, or rewrite anything! Break down every single sentence from Section 1 Paragraph 1 into logical phrase/clause pairs in this exact format: Polish phrase (English phrase), next Polish phrase (next English phrase). When all English phrases in Section 2 Paragraph 1 are read together sequentially, they MUST form the exact original text of Section 1 Paragraph 1 without skipping a single word.\n"
        "   - Write 'Paragraph 2' on its own line.\n"
        "   - CRITICAL REQUIREMENT FOR PARAGRAPH 2: You MUST take the EXACT SAME English sentences from Section 1 Paragraph 2 word-for-word. Do NOT summarize, shorten, simplify, or rewrite anything! Break down every single sentence from Section 1 Paragraph 2 into logical phrase/clause pairs in this exact format: Polish phrase (English phrase), next Polish phrase (next English phrase). When all English phrases in Section 2 Paragraph 2 are read together sequentially, they MUST form the exact original text of Section 1 Paragraph 2 without skipping a single word.\n"
        "4. Do NOT include any repeated sections like 'English Version (For Listening Reinforcement)' at the end.\n"
        "Ensure all section headers ('Section 1', 'Polish Translation', 'Section 2', 'Paragraph 1', 'Paragraph 2') are clearly separated by double newlines (\\n\\n) and are on their own lines without any other text. Do NOT use markdown bold/italic formatting or bullet points in the headers."
    )

    try:
        output_data = query_deepseek_with_system(system_prompt, user_prompt)
        generated_content = output_data['choices'][0]['message']['content'].strip()

        title, story_text = parse_story_response(generated_content)

        # Zapisz wygenerowaną historię do Firestore
        text_hash = hashlib.sha256(story_text.encode('utf-8')).hexdigest()
        stories_ref = db.collection('stories')
        
        # Sprawdź czy identyczna historia już istnieje
        existing_stories = stories_ref.where('user_email', '==', user_email).where('text_hash', '==', text_hash).limit(1).get()
        story_id = None
        for doc in existing_stories:
            story_id = doc.id
            
        if not story_id:
            story_lvl = analyze_cefr_level(story_text, title)
            new_story_data = {
                'user_email': user_email,
                'title': title,
                'text': story_text,
                'text_hash': text_hash,
                'level': story_lvl,
                'cefr_level': story_lvl,
                'timestamp': firestore.SERVER_TIMESTAMP,
                'part_number': 1
            }

            doc_ref = stories_ref.add(new_story_data)
            story_id = doc_ref[1].id

        return jsonify([{"generated_text": story_text, "title": title, "story_id": story_id}])
    except (KeyError, IndexError) as e:
        return jsonify({"error": "Nie udało się sparsować odpowiedzi z AI", "details": str(e)}), 500
    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Błąd połączenia z API: {str(e)}"}), 500
    except Exception as e:
        print(f"Błąd generowania domyślnego tekstu: {e}", flush=True)
        return jsonify({"error": f"Wystąpił błąd podczas generowania tekstu: {str(e)}"}), 500


@app.route("/api/user-settings", methods=['GET'])
def get_user_settings():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc = db.collection('user_settings').document(user_email).get()
        if doc.exists:
            return jsonify(doc.to_dict()), 200
        else:
            default_settings = {
                "language_level": "medium",
                "length": "medium",
                "is_factual": False,
                "protagonist": "",
                "genre": "adventure",
                "focus_area": "none",
                "is_popular_science": False,
                "scientific_bias": False,
                "scientific_communication": False,
                "scientific_language_link": False
            }
            return jsonify(default_settings), 200
    except Exception as e:
        return jsonify({"error": f"Błąd pobierania ustawień: {e}"}), 500


@app.route("/api/user-settings", methods=['POST'])
def save_user_settings():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    
    settings_data = {
        "language_level": data.get("language_level", "medium"),
        "length": data.get("length", "medium"),
        "is_factual": data.get("is_factual", False),
        "protagonist": data.get("protagonist", "").strip(),
        "genre": data.get("genre", "adventure"),
        "focus_area": data.get("focus_area", "none"),
        "is_popular_science": data.get("is_popular_science", False),
        "scientific_bias": data.get("scientific_bias", False),
        "scientific_communication": data.get("scientific_communication", False),
        "scientific_language_link": data.get("scientific_language_link", False)
    }

    try:
        db.collection('user_settings').document(user_email).set(settings_data)
        return jsonify({"message": "Ustawienia zapisane pomyślnie", "settings": settings_data}), 200
    except Exception as e:
        return jsonify({"error": f"Błąd zapisu ustawień: {e}"}), 500


@app.route("/api/user/daily-practice", methods=['GET', 'POST'])
def handle_daily_practice():
    """Zarządza licznikiem dziennego czasu ćwiczeń (Your daily practice) użytkownika."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    today_str = datetime.utcnow().strftime("%Y-%m-%d")

    if request.method == 'GET':
        practice_data = {"date": today_str, "seconds": 0, "target_minutes": 20}
        try:
            if 'db' in globals() and db is not None:
                user_doc = db.collection('users').document(user_email).get()
                if user_doc.exists:
                    stored = (user_doc.to_dict() or {}).get('daily_practice') or {}
                    if stored.get('date') == today_str:
                        practice_data = stored
        except Exception as e:
            print(f"Błąd odczytu daily_practice: {e}")
        return jsonify(practice_data), 200

    if request.method == 'POST':
        req_data = request.get_json(silent=True) or {}
        seconds_to_add = int(req_data.get('add_seconds', 0) or 0)
        set_seconds = req_data.get('seconds')
        target_minutes = int(req_data.get('target_minutes', 20) or 20)

        current_seconds = 0
        try:
            if 'db' in globals() and db is not None:
                user_ref = db.collection('users').document(user_email)
                user_doc = user_ref.get()
                if user_doc.exists:
                    stored = (user_doc.to_dict() or {}).get('daily_practice') or {}
                    if stored.get('date') == today_str:
                        current_seconds = int(stored.get('seconds', 0) or 0)

                if set_seconds is not None:
                    new_seconds = max(0, int(set_seconds))
                else:
                    new_seconds = max(0, current_seconds + seconds_to_add)

                updated_practice = {
                    "date": today_str,
                    "seconds": new_seconds,
                    "target_minutes": target_minutes,
                    "updated_at": datetime.utcnow().isoformat()
                }
                user_ref.set({"daily_practice": updated_practice}, merge=True)
                return jsonify(updated_practice), 200
        except Exception as e:
            print(f"Błąd zapisu daily_practice: {e}")
            return jsonify({"error": str(e)}), 500

        return jsonify({"date": today_str, "seconds": set_seconds or seconds_to_add, "target_minutes": target_minutes}), 200


@app.route("/api/feedback", methods=['POST'])
def submit_user_feedback():
    """Zapisuje zgłoszenie feedbacku, uwagi lub błędu od użytkownika w Firestore."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    ok_fb, retry_fb = check_rate_limit(f"feedback:{user_email}", 10, 3600)
    if not ok_fb:
        return jsonify({"error": f"Zbyt wiele zgłoszeń. Odczekaj {retry_fb} s."}), 429
    req_data = request.get_json(silent=True) or {}

    category = str(req_data.get("category", "suggestion") or "suggestion").strip()[:50]
    message = str(req_data.get("message", "") or "").strip()[:3000]
    if not message:
        return jsonify({"error": "Treść wiadomości nie może być pusta."}), 400

    feedback_doc = {
        "user_email": user_email,
        "category": category,
        "message": message,
        "created_at": datetime.utcnow().isoformat(),
        "user_agent": request.headers.get("User-Agent", ""),
        "status": "new"
    }

    try:
        if 'db' in globals() and db is not None:
            db.collection('user_feedback').add(feedback_doc)
        return jsonify({
            "success": True,
            "message": "Dziękujemy za przesłanie wiadomości! Twoja opinia pomaga rozwijać Speakling."
        }), 200
    except Exception as e:
        print(f"Błąd zapisu feedbacku: {e}")
        return jsonify({"error": f"Błąd zapisu feedbacku: {str(e)}"}), 500



# ### NOWE/ZMODYFIKOWANE ENDPOINTY DLA ZARZĄDZANIA HISTORIAMI PRZEZ FIRESTORE ###

def analyze_cefr_level(text, title=""):
    """
    Wyznacza realny poziom trudności językowej (CEFR: A1, A2, B1, B2, C1, C2)
    na podstawie analizy lingwistycznej tekstu (średnia długość zdań, średnia długość słów,
    odsetek słów wielosylabowych, wskaźnik czytelności Colemana-Liau oraz zaawansowane markery leksykalne).
    """
    combined = (str(title or '') + ' ' + str(text or '')).strip()
    if not combined:
        return "B1"
    
    sentences = [s.strip() for s in re.split(r"[.!?]+", str(text or '')) if s.strip()]
    if not sentences:
        sentences = [str(text or '')]
    
    words = [re.sub(r"[^a-zA-Z]", "", w).lower() for w in str(text or '').split()]
    words = [w for w in words if len(w) > 0]
    if not words:
        return "B1"
    
    total_words = len(words)
    total_chars = sum(len(w) for w in words)
    avg_sentence_len = total_words / max(1, len(sentences))
    avg_word_len = total_chars / total_words
    
    long_words = [w for w in words if len(w) >= 8]
    long_words_ratio = len(long_words) / total_words
    
    # Coleman-Liau Index: CLI = 0.0588 * L - 0.296 * S - 15.8
    L = (total_chars / total_words) * 100
    S = (len(sentences) / total_words) * 100
    cli = 0.0588 * L - 0.296 * S - 15.8
    
    c1_c2_markers = {
        "consequently", "nevertheless", "furthermore", "nonetheless", "notwithstanding",
        "ubiquitous", "meticulous", "subtle", "subtlety", "phenomenon", "phenomena",
        "paradigm", "discrepancy", "comprehensive", "inherent", "inherently", "profound",
        "intricate", "intricacy", "contemplate", "juxtaposition", "unprecedented",
        "cognitive", "comprehend", "fluctuation", "elucidate", "resilience", "manifest",
        "ambiguity", "philosophical", "psychological", "nuance", "nuanced", "scrutiny",
        "pervasive", "underpin", "divergence", "empowerment", "implication", "subsequent",
        "predominant", "aesthetic", "articulate", "rigorous", "equilibrium", "tenacious"
    }
    
    b2_markers = {
        "moreover", "significant", "significantly", "despite", "eventually", "apparently",
        "convenient", "efficient", "frequently", "immediately", "opportunity", "challenge",
        "influence", "describe", "structure", "experience", "confidence", "environment",
        "potential", "essential", "crucial", "accurate", "perspective", "approach",
        "establish", "maintain", "adequate", "illustrate", "emphasize", "primary"
    }
    
    advanced_found = sum(1 for w in words if w in c1_c2_markers)
    b2_found = sum(1 for w in words if w in b2_markers)
    advanced_density = (advanced_found * 2 + b2_found) / total_words
    
    if avg_sentence_len < 9: asl_pt = 1
    elif avg_sentence_len < 13: asl_pt = 2
    elif avg_sentence_len < 17: asl_pt = 3
    elif avg_sentence_len < 22: asl_pt = 4
    elif avg_sentence_len < 27: asl_pt = 5
    else: asl_pt = 6
    
    if avg_word_len < 4.25: awl_pt = 1
    elif avg_word_len < 4.55: awl_pt = 2
    elif avg_word_len < 4.90: awl_pt = 3
    elif avg_word_len < 5.30: awl_pt = 4
    elif avg_word_len < 5.75: awl_pt = 5
    else: awl_pt = 6
    
    if long_words_ratio < 0.08: lw_pt = 1
    elif long_words_ratio < 0.14: lw_pt = 2
    elif long_words_ratio < 0.20: lw_pt = 3
    elif long_words_ratio < 0.26: lw_pt = 4
    elif long_words_ratio < 0.32: lw_pt = 5
    else: lw_pt = 6
    
    bonus = 0.0
    if advanced_density > 0.02: bonus += 0.8
    elif advanced_density > 0.01: bonus += 0.4
    
    if cli >= 11: bonus += 0.6
    elif cli >= 9: bonus += 0.3
    elif cli < 4: bonus -= 0.5
    
    score = (asl_pt * 0.30) + (awl_pt * 0.35) + (lw_pt * 0.35) + bonus
    
    if score < 1.7: return "A1"
    elif score < 2.6: return "A2"
    elif score < 3.6: return "B1"
    elif score < 4.6: return "B2"
    elif score < 5.6: return "C1"
    else: return "C2"


@app.route("/api/stories", methods=['GET'])
def get_all_stories_firestore():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        stories_ref = db.collection('stories')
        docs = stories_ref.where('user_email', '==', user_email).stream()
        
        stories_list = []
        for doc in docs:
            story_data = doc.to_dict()
            story_data['id'] = doc.id
            if 'timestamp' in story_data and story_data['timestamp']:
                if hasattr(story_data['timestamp'], 'isoformat'):
                    story_data['timestamp'] = story_data['timestamp'].isoformat()
                else:
                    story_data['timestamp'] = str(story_data['timestamp'])
            
            # Zapewnij poprawny poziom CEFR i kategorię (również z custom_details dla istniejących historii)
            details = story_data.get('custom_details', '') or ''
            explicit_lvl_match = re.search(r'(?:tailored for|level)\s*:?\s*([A-C][1-2])\b', details, re.IGNORECASE) or re.search(r'\b([A-C][1-2])\s*CEFR\b', details, re.IGNORECASE)
            if explicit_lvl_match:
                story_data['level'] = explicit_lvl_match.group(1).upper()
                story_data['cefr_level'] = explicit_lvl_match.group(1).upper()
            elif not story_data.get('level'):
                computed_lvl = analyze_cefr_level(story_data.get('text', ''), story_data.get('title', ''))
                story_data['level'] = computed_lvl
                story_data['cefr_level'] = computed_lvl

            if not story_data.get('category'):
                st_topics = story_data.get('topics')
                if st_topics and len(st_topics) > 0:
                    story_data['category'] = st_topics[0]
            if story_data.get('category', '').lower() == 'technology':
                story_data['category'] = 'Tech'
                
            stories_list.append(story_data)
        
        # Sortowanie w Pythonie, aby uniknąć konieczności tworzenia indeksów złożonych w Firebase
        stories_list.sort(key=lambda x: x.get('timestamp') or '', reverse=True)
        
        return jsonify(stories_list)
    except Exception as e:
        return jsonify({"error": f"Błąd podczas pobierania historii z Firestore: {e}"}), 500


def generate_story_image_url(title, text, random_seed=False):
    """Generuje adres URL obrazu AI dopasowanego do treści i klimatu opowieści."""
    visual_prompt = ""
    try:
        if client:
            system_msg = (
                "You are an expert art director. Given a story title and text, "
                "write a single, vivid English image prompt (12 to 20 words) describing a cinematic, photorealistic scene "
                "that best captures the atmosphere, setting, and mood of this story. "
                "Output ONLY the prompt text, without any introductory words or quotes."
            )
            user_msg = f"Title: {title}\nStory excerpt: {text[:600] if text else ''}"
            resp = client.chat.completions.create(
                model=MODEL_NAME,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg}
                ],
                max_tokens=60,
                temperature=0.7
            )
            visual_prompt = resp.choices[0].message.content.strip().strip('"').strip("'")
    except Exception as e:
        print(f"Błąd generowania promptu przez AI: {e}", flush=True)

    if not visual_prompt:
        first_sentence = text.split('.')[0] if text else ""
        visual_prompt = f"{title}. {first_sentence[:120]}, cinematic photography, realistic, high detail"

    clean_prompt = visual_prompt.strip().replace("\n", " ")
    if random_seed:
        seed = random.randint(1000, 999999)
    else:
        seed = abs(hash(title + (text[:100] if text else ""))) % 1000000

    encoded = urllib.parse.quote(clean_prompt)
    return f"https://image.pollinations.ai/prompt/{encoded}?width=600&height=400&seed={seed}"


@app.route("/api/stories", methods=['POST'])
def add_story_firestore():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    title = data.get('title')
    text = data.get('text')

    if not title or not text:
        return jsonify({"error": "Tytuł i tekst są wymagane"}), 400
    
    try:
        text_hash = hashlib.sha256(text.encode('utf-8')).hexdigest()

        stories_ref = db.collection('stories')
        existing_stories = stories_ref.where('user_email', '==', user_email).where('text_hash', '==', text_hash).limit(1).get()
        for doc in existing_stories:
            return jsonify({"message": "Historia o tej treści już istnieje", "id": doc.id}), 200

        # Wygeneruj dedykowane zdjęcie dla historii jeśli nie podano
        image_url = data.get('image_url') or generate_story_image_url(title, text)

        # Dodaj nową historię dla konkretnego użytkownika z analizą CEFR
        requested_lvl = data.get('level') or data.get('cefr_level')
        story_lvl = str(requested_lvl).upper().strip() if requested_lvl else analyze_cefr_level(text, title)

        story_topics = data.get('topics') or ([data.get('category')] if data.get('category') else [])
        story_category = data.get('category') or (story_topics[0] if story_topics else 'General')
        if story_category.lower() == 'technology':
            story_category = 'Tech'

        new_story_data = {
            'user_email': user_email,
            'title': title,
            'text': text,
            'text_hash': text_hash,
            'read_progress': data.get('read_progress', 0),
            'image_url': image_url,
            'level': story_lvl,
            'cefr_level': story_lvl,
            'category': story_category,
            'topics': story_topics,
            'timestamp': firestore.SERVER_TIMESTAMP
        }
        doc_ref = stories_ref.add(new_story_data)
        
        added_doc = doc_ref[1].get() 
        added_story = added_doc.to_dict()
        added_story['id'] = added_doc.id
        if 'timestamp' in added_story and added_story['timestamp']:
            if hasattr(added_story['timestamp'], 'isoformat'):
                added_story['timestamp'] = added_story['timestamp'].isoformat()
            else:
                added_story['timestamp'] = str(added_story['timestamp'])
        
        return jsonify(added_story), 201
    except Exception as e:
        return jsonify({"error": f"Błąd podczas dodawania historii do Firestore: {e}"}), 500


@app.route("/api/stories/<string:story_id>", methods=['DELETE'])
def delete_story_firestore(story_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc_ref = db.collection('stories').document(story_id)
        doc = doc_ref.get()
        if not doc.exists:
            return jsonify({"error": "Historia nie istnieje"}), 404
        
        if doc.to_dict().get('user_email') != user_email:
            return jsonify({"error": "Brak uprawnień do usunięcia tej historii"}), 403

        doc_ref.delete()
        return jsonify({"message": "Historia usunięta pomyślnie"}), 200
    except Exception as e:
        return jsonify({"error": f"Błąd podczas usuwania historii z Firestore: {e}"}), 500


@app.route("/api/stories/<string:story_id>", methods=['PUT'])
def update_story_firestore(story_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    updates = {}

    if 'title' in data:
        new_title = data.get('title')
        if not new_title or not new_title.strip():
            return jsonify({"error": "Tytuł nie może być pusty"}), 400
        updates['title'] = new_title.strip()

    if 'image_url' in data:
        updates['image_url'] = data['image_url']

    if 'read_progress' in data or 'progress' in data:
        raw_val = data.get('read_progress') if 'read_progress' in data else data.get('progress')
        try:
            val = int(raw_val)
            updates['read_progress'] = max(0, min(100, val))
        except (ValueError, TypeError):
            pass

    if not updates:
        return jsonify({"error": "Brak danych do aktualizacji"}), 400

    try:
        doc_ref = db.collection('stories').document(story_id)
        doc = doc_ref.get()
        if not doc.exists:
            return jsonify({"error": "Historia nie istnieje"}), 404
        
        if doc.to_dict().get('user_email') != user_email:
            return jsonify({"error": "Brak uprawnień do edycji tej historii"}), 403

        doc_ref.update(updates)
        return jsonify({"message": "Historia zaktualizowana pomyślnie", "updates": updates}), 200
    except Exception as e:
        return jsonify({"error": f"Błąd podczas aktualizowania historii w Firestore: {e}"}), 500


@app.route("/api/stories/<string:story_id>/generate-image", methods=['POST'])
def generate_story_image_endpoint(story_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc_ref = db.collection('stories').document(story_id)
        doc = doc_ref.get()
        if not doc.exists:
            return jsonify({"error": "Historia nie istnieje"}), 404
        
        story_data = doc.to_dict()
        if story_data.get('user_email') != user_email:
            return jsonify({"error": "Brak uprawnień"}), 403

        title = story_data.get('title', '')
        text = story_data.get('text', '')
        image_url = generate_story_image_url(title, text, random_seed=True)

        doc_ref.update({'image_url': image_url})
        return jsonify({"message": "Zdjęcie wygenerowane pomyślnie", "image_url": image_url}), 200
    except Exception as e:
        return jsonify({"error": f"Błąd generowania zdjęcia: {e}"}), 500



@app.route("/api/stories/<string:story_id>", methods=['GET'])
def get_story_by_id_firestore(story_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc = db.collection('stories').document(story_id).get()
        if doc.exists:
            story_data = doc.to_dict()
            if story_data.get('user_email') != user_email:
                return jsonify({"error": "Brak uprawnień do wyświetlenia tej historii"}), 403
            
            story_data['id'] = doc.id
            if 'timestamp' in story_data and story_data['timestamp']:
                if hasattr(story_data['timestamp'], 'isoformat'):
                    story_data['timestamp'] = story_data['timestamp'].isoformat()
                else:
                    story_data['timestamp'] = str(story_data['timestamp'])
            return jsonify(story_data)
        else:
            return jsonify({"error": "Historia nie znaleziona"}), 404
    except Exception as e:
        return jsonify({"error": f"Błąd podczas pobierania historii z Firestore: {e}"}), 500


@app.route("/api/stories/<string:story_id>/parts", methods=['GET'])
def get_story_parts_firestore(story_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        root_doc = db.collection('stories').document(story_id).get()
        if not root_doc.exists:
            return jsonify({"error": "Historia nie istnieje"}), 404
            
        root_data = root_doc.to_dict()
        if root_data.get('user_email') != user_email:
            return jsonify({"error": "Brak uprawnień"}), 403
            
        root_id = root_data.get('parent_id') or story_id
        
        if root_data.get('parent_id'):
            root_doc = db.collection('stories').document(root_id).get()
            if root_doc.exists:
                root_data = root_doc.to_dict()
        
        def enrich_part(p):
            det = p.get('custom_details', '') or ''
            m = re.search(r'(?:tailored for|level)\s*:?\s*([A-C][1-2])\b', det, re.IGNORECASE) or re.search(r'\b([A-C][1-2])\s*CEFR\b', det, re.IGNORECASE)
            if m:
                p['level'] = m.group(1).upper()
                p['cefr_level'] = m.group(1).upper()
            elif not p.get('level'):
                comp = analyze_cefr_level(p.get('text', ''), p.get('title', ''))
                p['level'] = comp
                p['cefr_level'] = comp
            if not p.get('category'):
                t_list = p.get('topics')
                if t_list and len(t_list) > 0:
                    p['category'] = t_list[0]
            if p.get('category', '').lower() == 'technology':
                p['category'] = 'Tech'
            return p

        parts_list = []
        root_part = root_data.copy()
        root_part['id'] = root_id
        root_part['part_number'] = root_part.get('part_number', 1)
        if 'timestamp' in root_part and root_part['timestamp']:
            if hasattr(root_part['timestamp'], 'isoformat'):
                root_part['timestamp'] = root_part['timestamp'].isoformat()
            else:
                root_part['timestamp'] = str(root_part['timestamp'])
        parts_list.append(enrich_part(root_part))
        
        child_docs = db.collection('stories').where('parent_id', '==', root_id).get()
        for doc in child_docs:
            doc_data = doc.to_dict()
            doc_data['id'] = doc.id
            doc_data['part_number'] = doc_data.get('part_number', 2)
            if 'timestamp' in doc_data and doc_data['timestamp']:
                if hasattr(doc_data['timestamp'], 'isoformat'):
                    doc_data['timestamp'] = doc_data['timestamp'].isoformat()
                else:
                    doc_data['timestamp'] = str(doc_data['timestamp'])
            parts_list.append(enrich_part(doc_data))
            
        parts_list.sort(key=lambda x: x.get('part_number', 1))
        
        return jsonify(parts_list), 200
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Błąd pobierania części historii: {e}"}), 500


# ### NOWE ENDPOINTY DLA SŁOWNIKA (VOCABULARY) DLA UŻYTKOWNIKA ###

@app.route("/api/vocabulary", methods=['GET'])
def get_vocabulary():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    story_id = request.args.get('story_id')

    try:
        query = db.collection('vocabulary').where('user_email', '==', user_email)
        if story_id:
            raw_ids = [s.strip() for s in story_id.split(',') if s.strip()]
            prefixes = ['standup_phrase_custom_', 'standup_phrase_', 'standup_custom_', 'standup_', 'media_custom_', 'media_', 'custom_']
            
            # 1. Priorytetowo zachowaj dokładne ID żądane przez klienta na początku listy
            ordered_variants = []
            seen_variants = set()
            for sid in raw_ids:
                if sid and sid not in seen_variants:
                    seen_variants.add(sid)
                    ordered_variants.append(sid)

            # 2. Wyodrębnij czyste identyfikatory bazowe (bez nakładających się prefiksów)
            bases = set()
            for sid in raw_ids:
                base = sid
                for p in prefixes:
                    if base.startswith(p):
                        base = base[len(p):]
                if base:
                    bases.add(base)

            # 3. Dodaj warianty bazowe z dozwolonymi prefiksami, uporządkowane według ważności
            allowed_prefixes = ['custom_', '', 'media_', 'media_custom_', 'standup_', 'standup_custom_', 'standup_phrase_', 'standup_phrase_custom_']
            for b in sorted(bases):
                for p in allowed_prefixes:
                    cand = f"{p}{b}"
                    if cand and cand not in seen_variants:
                        seen_variants.add(cand)
                        ordered_variants.append(cand)

            variant_list = ordered_variants
            if len(variant_list) == 1:
                query = query.where('story_id', '==', variant_list[0])
            elif len(variant_list) > 1:
                query = query.where('story_id', 'in', variant_list[:30])

        docs = query.stream()
        vocab_list = []
        seen_words = set()
        for doc in docs:
            data = doc.to_dict()
            data['id'] = doc.id
            if 'timestamp' in data and data['timestamp']:
                if hasattr(data['timestamp'], 'isoformat'):
                    data['timestamp'] = data['timestamp'].isoformat()
                else:
                    data['timestamp'] = str(data['timestamp'])

            orig_lower = (data.get('original') or '').strip().lower()
            if story_id and orig_lower in seen_words:
                continue
            if orig_lower:
                seen_words.add(orig_lower)

            vocab_list.append(data)
        
        # Sortowanie w Pythonie chronologicznie (od najnowszych)
        vocab_list.sort(key=lambda x: x.get('timestamp') or '', reverse=True)
        return jsonify(vocab_list)
    except Exception as e:
        return jsonify({"error": f"Błąd podczas pobierania słownika: {e}"}), 500


def get_base_form(word, translation, user_email=None):
    cache_key = f"{str(word).strip().lower()}__#__{str(translation).strip().lower()}"
    if cache_key in BASE_FORM_CACHE:
        return BASE_FORM_CACHE[cache_key]

    try:
        system_prompt = (
            "Jesteś profesjonalnym lektorem i lingwistą języka angielskiego.\n"
            "Otrzymasz angielskie słowo lub frazę wyciągniętą bezpośrednio z tekstu oraz jego tłumaczenie. Twoim zadaniem jest przekształcenie tego słowa/frazy do jego podstawowej formy słownikowej (Base form / Lemma / Infinitive) TYLKO i WYŁĄCZNIE wtedy, gdy wynika to z odmiany przez czasy, osoby, liczby lub stopnie.\n\n"
            "CRITICAL RULES:\n"
            "1. Dokonuj konwersji TYLKO dla rzeczywistych odmian gramatycznych:\n"
            "   - Czasowniki w czasach przeszłych, przyszłych lub z końcówką -ing/-s sprowadź do bezokolicznika (np. 'went' -> 'go', 'compelled' -> 'compel', 'topped' -> 'top' (jako czasownik, np. przewyższać), 'running' -> 'run').\n"
            "   - Rzeczowniki w liczbie mnogiej sprowadź do liczby pojedynczej (np. 'children' -> 'child', 'dogs' -> 'dog').\n"
            "   - Przymiotniki i przysłówki w stopniu wyższym lub najwyższym sprowadź do stopnia równego (np. 'colder' -> 'cold', 'best' -> 'good').\n"
            "2. BEZWZGLĘDNY ZAKAZ upraszczania słów złożonych lub pochodnych, które stanowią osobne hasła słownikowe:\n"
            "   - Przymiotnik 'newfound' to osobne słowo (nowo odkryty) i jego formą podstawową jest nadal 'newfound' (NIGDY nie skracaj go do 'new'!).\n"
            "   - Słowo 'helpless' to 'helpless' (nie zmieniaj na 'help').\n"
            "   - Słowo 'meaningful' to 'meaningful' (nie zmieniaj na 'meaning' lub 'mean').\n"
            "3. Jeśli słowo jest już w swojej podstawowej formie słownikowej (np. przymiotnik 'newfound', czasownik 'go', rzeczownik 'dog'), zwróć je dokładnie w takiej samej postaci, bez żadnych zmian.\n"
            "4. Dopasuj polskie tłumaczenie tak, aby odpowiadało zwróconej formie podstawowej (np. dla czasownika 'top' -> 'przewyższać/pokrywać', a nie 'góra/szczyt' jeśli w tekście był to czasownik).\n"
            "5. BEZWZGLĘDNY ZAKAZ SKRACANIA FRAZ I ZDAŃ: Jeśli otrzymasz frazę składającą się z wielu słów (np. całe zdanie), NIE skracaj jej do pojedynczego słowa. Zwróć całą frazę w niezmienionej postaci lub z delikatnie poprawioną gramatyką bazową.\n"
            "6. Zwróć dane w formacie JSON z kluczami:\n"
            "   - 'original': słowo/fraza w formie podstawowej (str)\n"
            "   - 'translated': polskie tłumaczenie formy podstawowej (str)\n"
            "7. Odpowiedz wyłącznie poprawnym kodem JSON bez dodatkowych komentarzy czy formatowania markdown."
        )

        input_data = {
            "word": word,
            "translation": translation
        }

        ai_response = track_chat_completion(
            user_email=user_email,
            feature="get_base_form",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(input_data, ensure_ascii=False)}
            ],
            response_format={"type": "json_object"},
            max_tokens=90
        )

        content = ai_response.choices[0].message.content.strip()
        
        if content.startswith("```"):
            lines = content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            content = "\n".join(lines).strip()

        res_json = json.loads(content)
        ret_org = res_json.get('original', word).strip()
        ret_trans = res_json.get('translated', translation).strip()

        if len(BASE_FORM_CACHE) > 2000:
            BASE_FORM_CACHE.clear()
        BASE_FORM_CACHE[cache_key] = (ret_org, ret_trans)

        return ret_org, ret_trans
    except Exception as e:
        print(f"Error in get_base_form: {e}")
        return word, translation


@app.route("/api/vocabulary", methods=['POST'])
def add_vocabulary():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    original = data.get('original', '').strip()
    translated = data.get('translated', '').strip()
    story_id = (data.get('story_id') or '').strip()
    if not story_id or story_id in ['null', 'undefined']:
        story_id = 'demo_default'
    context_sentence = data.get('context_sentence', '').strip()
    item_type = data.get('item_type', '').strip() or ('phrase' if len(original.split()) > 1 else 'word')
    chunk_type = data.get('chunk_type', '').strip()

    if not original or not translated:
        return jsonify({"error": "Wyrażenie oryginalne i tłumaczenie są wymagane"}), 400

    # Sprowadź do formy podstawowej za pomocą AI TYLKO pojedyncze słówka (NIGDY frazy/wyrażenia!)
    # Jeśli użytkownik zapisuje wyrażenie (phrase) lub tekst składa się z wielu słów, zachowaj dokładnie wybraną frazę.
    if item_type == 'word' and len(original.split()) == 1:
        original, translated = get_base_form(original, translated, user_email)

    try:
        # Sprawdź duplikaty w ramach tej samej historii (case-insensitive)
        query = db.collection('vocabulary').where('user_email', '==', user_email)
        if story_id:
            query = query.where('story_id', '==', story_id)
        existing_docs = query.stream()
        orig_lower = original.strip().lower()
        
        for doc in existing_docs:
            doc_data = doc.to_dict()
            if (doc_data.get('original') or '').strip().lower() == orig_lower:
                updates = {}
                if doc_data.get('translated') != translated:
                    updates['translated'] = translated
                    doc_data['translated'] = translated
                if context_sentence and doc_data.get('context_sentence') != context_sentence:
                    updates['context_sentence'] = context_sentence
                    doc_data['context_sentence'] = context_sentence
                if item_type and doc_data.get('item_type') != item_type:
                    updates['item_type'] = item_type
                    doc_data['item_type'] = item_type
                if chunk_type and doc_data.get('chunk_type') != chunk_type:
                    updates['chunk_type'] = chunk_type
                    doc_data['chunk_type'] = chunk_type
                if updates:
                    db.collection('vocabulary').document(doc.id).update(updates)
                doc_data['id'] = doc.id
                if 'timestamp' in doc_data and doc_data['timestamp']:
                    if hasattr(doc_data['timestamp'], 'isoformat'):
                        doc_data['timestamp'] = doc_data['timestamp'].isoformat()
                    else:
                        doc_data['timestamp'] = str(doc_data['timestamp'])
                else:
                    doc_data['timestamp'] = datetime.utcnow().isoformat()
                return jsonify(doc_data), 200

        new_entry = {
            'user_email': user_email,
            'original': original,
            'translated': translated,
            'story_id': story_id,
            'context_sentence': context_sentence,
            'item_type': item_type,
            'chunk_type': chunk_type,
            'timestamp': firestore.SERVER_TIMESTAMP
        }
        doc_ref = db.collection('vocabulary').add(new_entry)
        added_id = doc_ref[1].id
        added_data = {
            'id': added_id,
            'user_email': user_email,
            'original': original,
            'translated': translated,
            'story_id': story_id,
            'context_sentence': context_sentence,
            'item_type': item_type,
            'chunk_type': chunk_type,
            'timestamp': datetime.utcnow().isoformat()
        }
        return jsonify(added_data), 201
    except Exception as e:
        return jsonify({"error": f"Błąd podczas dodawania do słownika: {e}"}), 500


@app.route("/api/vocabulary/<string:original_word>", methods=['DELETE'])
def delete_vocabulary(original_word):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    story_id = request.args.get('story_id')
    raw_story_ids = {s.strip() for s in (story_id or '').split(',') if s.strip()}

    try:
        # Sprawdź najpierw czy original_word to ID dokumentu
        doc_ref = db.collection('vocabulary').document(original_word)
        doc = doc_ref.get()
        if doc.exists and doc.to_dict().get('user_email') == user_email:
            doc_data = doc.to_dict()
            target_orig = (doc_data.get('original') or '').strip().lower()
            target_sid = (doc_data.get('story_id') or '').strip()
            doc_ref.delete()

            # Usuń również ewentualne duplikaty tego samego słówka w ramach tego samego wideo/historii
            if target_orig:
                allowed_sids = set(raw_story_ids)
                if target_sid:
                    allowed_sids.add(target_sid)
                if allowed_sids:
                    for d in db.collection('vocabulary').where('user_email', '==', user_email).stream():
                        d_data = d.to_dict()
                        if (d_data.get('original') or '').strip().lower() == target_orig:
                            d_sid = (d_data.get('story_id') or '').strip()
                            if d_sid in allowed_sids:
                                db.collection('vocabulary').document(d.id).delete()

            return jsonify({"message": "Usunięto wyrażenie ze słownika"}), 200

        # W przeciwnym razie usuń po polu original (case-insensitive)
        target_orig = original_word.strip().lower()
        docs = db.collection('vocabulary').where('user_email', '==', user_email).stream()
        deleted_count = 0
        for d in docs:
            d_data = d.to_dict()
            if (d_data.get('original') or '').strip().lower() == target_orig:
                d_sid = (d_data.get('story_id') or '').strip()
                if not raw_story_ids or d_sid in raw_story_ids:
                    db.collection('vocabulary').document(d.id).delete()
                    deleted_count += 1
        return jsonify({"message": f"Usunięto {deleted_count} wyrażeń ze słownika"}), 200
    except Exception as e:
        return jsonify({"error": f"Błąd podczas usuwania ze słownika: {e}"}), 500


@app.route("/api/vocabulary/<string:word_id>", methods=['PUT'])
def update_vocabulary(word_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    try:
        # Szukaj dokumentu po ID lub po polu original
        target_doc_ref = None
        doc = db.collection('vocabulary').document(word_id).get()
        if doc.exists and doc.to_dict().get('user_email') == user_email:
            target_doc_ref = db.collection('vocabulary').document(word_id)
        else:
            matches = db.collection('vocabulary').where('user_email', '==', user_email).where('original', '==', word_id).limit(1).get()
            for m in matches:
                target_doc_ref = db.collection('vocabulary').document(m.id)
                break

        if not target_doc_ref:
            return jsonify({"error": "Słówko nie zostało znalezione"}), 404

        update_fields = {}
        allowed = ['original', 'translated', 'status', 'context_sentence', 'topic', 'level', 'definition', 'part_of_speech', 'phonetic']
        for k in allowed:
            if k in data:
                update_fields[k] = data[k]

        if update_fields:
            target_doc_ref.update(update_fields)

        updated_doc = target_doc_ref.get()
        res = updated_doc.to_dict()
        res['id'] = target_doc_ref.id
        return jsonify(res), 200
    except Exception as e:
        return jsonify({"error": f"Błąd aktualizacji słówka: {e}"}), 500


@app.route("/api/vocabulary/<string:word_id>/mnemonic", methods=['POST'])
def generate_mnemonic(word_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc_ref = db.collection('vocabulary').document(word_id)
        doc = doc_ref.get()
        if not doc.exists:
            return jsonify({"error": "Słowo nie istnieje"}), 404
        
        word_data = doc.to_dict()
        if word_data.get('user_email') != user_email:
            return jsonify({"error": "Brak dostępu do tego słowa"}), 403

        # Sprawdź cache
        if 'mnemonic' in word_data and word_data['mnemonic']:
            return jsonify(word_data['mnemonic']), 200

        original = word_data.get('original', '')
        translated = word_data.get('translated', '')
        pronunciation = word_data.get('pronunciation_hint', '')

        system_prompt = (
            "Jesteś zaawansowanym silnikiem mnemotechnicznym (Metoda Słów Haczyków / Fonetyczna).\n"
            "Twoim zadaniem jest stworzyć absurdalne skojarzenie łączące angielskie słowo z językiem polskim wyłącznie na podstawie jego rzeczywistego BRZMIENIA (wymowy fonetycznej).\n\n"
            "CRITICAL RULES (Strict Enforcement):\n"
            "1. Określ rzeczywistą wymowę angielskiego słowa (np. 'bury' brzmi jak [beri], 'pork' brzmi jak [pok], 'chicken' brzmi jak [czikin]).\n"
            "2. KATEGORYCZNIE ZABRANIA SIĘ używania angielskiego słowa jako skojarzenia dźwiękowego ('audio_anchor').\n"
            "3. 'audio_anchor' MUSI być PRAWDZIWYM, istniejącym w języku polskim słowem lub powszechnie znaną frazą o jasnym znaczeniu. \n"
            "   BEZWARUNKOWY ZAKAZ wymyślania sztucznych słów (np. 'czikin', 'bif') lub tworzenia bezsensownych rymów bazujących na pisowni (np. bury -> 'buracz').\n"
            "4. Skojarzenie dźwiękowe ('audio_anchor') musi brzmieć jak najdokładniejszy odpowiednik wymowy angielskiej słyszanej przez ucho.\n"
            "5. Dynamiczna scena ('dynamic_scene') musi być zabawną, absurdalną historią, w której występują:\n"
            "   - Skojarzenie dźwiękowe ('audio_anchor')\n"
            "   - Polskie znaczenie tego słowa ('translation')\n"
            "   Oba te słowa kluczowe (oraz ich odmiany gramatyczne) MUSZĄ być zapisane WIELKIMI LITERAMI (ALL CAPS) w opisie sceny.\n"
            "6. WARUNEK AWARYJNY (FALLBACK): Jeśli kategorycznie nie potrafisz znaleźć żadnego prawdziwego, istniejącego w języku polskim słowa lub zwrotu zbliżonego fonetycznie do wymowy angielskiego słowa, pod żadnym pozorem nie wymyślaj sztucznego słowa. Zamiast tego zwróć dokładnie:\n"
            "   {\n"
            "     \"audio_anchor\": \"Brak dopasowania\",\n"
            "     \"abstract_image\": \"\",\n"
            "     \"dynamic_scene\": \"Nie udało się odnaleźć poprawnego polskiego słowa-klucza o podobnym brzmieniu.\"\n"
            "   }\n\n"
            "PRZYKŁADY POPRAWNEGO PROCESU MYŚLENIA:\n"
            "--- Przykład 1 ---\n"
            "Słowo: 'chicken' -> Wymowa: [czikin]\n"
            "Szukam prawdziwych polskich słów brzmiących jak [czikin] -> np. 'CZYŻYK W KINIE' (czy-żyk w ki-nie) lub 'CZYJ KIN'.\n"
            "Znaczenie: 'kurczak'\n"
            "Wyjście JSON:\n"
            "{\n"
            "  \"audio_anchor\": \"CZYŻYK W KINIE\",\n"
            "  \"abstract_image\": \"Mały ptaszek czyżyk siedzi w ciemnej sali kinowej z ogromnym kubełkiem popcornu.\",\n"
            "  \"dynamic_scene\": \"Nagle na ekranie zamiast filmu pojawia się wielki, pieczony KURCZAK. Wściekły CZYŻYK W KINIE rzuca popcornem w ekran i krzyczy: Kto włączył ten film z KURCZAKIEM?!\"\n"
            "}\n\n"
            "--- Przykład 2 ---\n"
            "Słowo: 'bury' -> Wymowa: [beri]\n"
            "Szukam prawdziwych polskich słów brzmiących jak [beri] -> np. 'BERET'. (NIGDY 'bury' czy 'buracz'!).\n"
            "Znaczenie: 'zakopoć'\n"
            "Wyjście JSON:\n"
            "{\n"
            "  \"audio_anchor\": \"BERET\",\n"
            "  \"abstract_image\": \"Ogromny, czerwony beret z antenką leży porzucony na środku trawnika.\",\n"
            "  \"dynamic_scene\": \"Podbiegasz do trawnika z łopatą i zaczynasz gorączkowo ZAKOPYWAĆ ten wielki BERET w ziemi, bo prezes zabronił nosić BERETÓW. Kiedy kończysz go ZAKOPYWAĆ, z ziemi wyrasta flaga.\"\n"
            "}\n\n"
            "--- Przykład 3 ---\n"
            "Słowo: 'pork' -> Wymowa: [pok]\n"
            "Szukam prawdziwych polskich słów brzmiących jak [pok] -> np. 'PORT' lub 'PORY' (warzywo).\n"
            "Znaczenie: 'wieprzowina'\n"
            "Wyjście JSON:\n"
            "{\n"
            "  \"audio_anchor\": \"PORT\",\n"
            "  \"abstract_image\": \"Wielki port morski z gigantycznymi statkami kontenerowymi cumującymi przy nabrzeżu.\",\n"
            "  \"dynamic_scene\": \"Wchodzisz do wielkiego PORTU, a zamiast wody w basenach portowych pływa płynny tłuszcz, w którym unoszą się gigantyczne kotlety schabowe. Kapitan krzyczy: Cała WIEPRZOWINA musi natychmiast opuścić PORT!\"\n"
            "}\n\n"
            "Zwróć strukturę w formacie JSON z kluczami: 'audio_anchor', 'abstract_image', 'dynamic_scene'.\n"
            "Odpowiedz wyłącznie poprawnym kodem JSON bez dodatkowych komentarzy czy formatowania markdown."
        )

        input_data = {
            "word": original,
            "translation": translated,
            "pronunciation": pronunciation
        }

        user_prompt = json.dumps(input_data, ensure_ascii=False)
        print(f"=== OPENAI INPUT FOR {word_id} ===")
        print(f"Word: {original} | Trans: {translated}")
        print(f"User Prompt: {user_prompt}")

        ai_response = track_chat_completion(
            user_email=user_email,
            feature="mnemonic",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"}
        )

        content = ai_response.choices[0].message.content.strip()
        print(f"=== OPENAI OUTPUT FOR {word_id} ===")
        print(content)
        
        if content.startswith("```"):
            lines = content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            content = "\n".join(lines).strip()

        mnemonic_json = json.loads(content)
        
        # Zapisz w cache
        doc_ref.update({'mnemonic': mnemonic_json})

        return jsonify(mnemonic_json), 200
    except Exception as e:
        print(f"Error generating mnemonic: {e}")
        return jsonify({"error": f"Błąd generowania mnemotechniki: {str(e)}"}), 500


@app.route("/api/vocabulary/<string:word_id>/quiz", methods=['POST'])
def generate_quiz(word_id):
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    try:
        doc_ref = db.collection('vocabulary').document(word_id)
        doc = doc_ref.get()
        word_data = None
        
        if doc.exists:
            word_data = doc.to_dict()
            if word_data.get('user_email') != user_email:
                return jsonify({"error": "Brak dostępu do tego słowa"}), 403
        else:
            # Słownik wyszukuje po originalnym słowie jako fallback
            query = db.collection('vocabulary').where('user_email', '==', user_email).where('original', '==', word_id).limit(1).get()
            for d in query:
                doc_ref = db.collection('vocabulary').document(d.id)
                word_data = d.to_dict()
                break

        if not word_data:
            return jsonify({"error": "Słowo nie istnieje"}), 404

        # Sprawdź cache
        if 'quiz' in word_data and word_data['quiz']:
            cached_quiz = word_data['quiz']
            # Upewnij się, że opcje mają pole 'translation' oraz dodatkowe ćwiczenia istnieją
            options = cached_quiz.get('options', [])
            has_translations = all(isinstance(opt, dict) and 'translation' in opt for opt in options) if options else False
            has_extra_exercises = (
                'extra_exercises' in cached_quiz and
                isinstance(cached_quiz['extra_exercises'], dict) and
                'pl_to_en' in cached_quiz['extra_exercises'] and
                'en_blank' in cached_quiz['extra_exercises'] and
                cached_quiz['extra_exercises']['pl_to_en'] and
                cached_quiz['extra_exercises']['en_blank']
            )
            if has_translations and has_extra_exercises:
                return jsonify(cached_quiz), 200

        original = word_data.get('original', '')
        translated = word_data.get('translated', '')

        system_prompt = (
            "Jesteś zaawansowanym asystentem do nauki języka angielskiego.\n"
            "Twoim zadaniem jest wygenerowanie pytania quizowego typu jednokrotnego wyboru (3 opcje) dla podanego angielskiego słowa lub frazy (Target word), oraz dodatkowych ćwiczeń.\n\n"
            "Cel quizu synonimów: Użytkownik musi wskazać jedno słowo/frazę spośród 3 podanych, którego znaczenie jest najbardziej zbliżone (synonim) do słowa głównego (Target word).\n"
            "Cel dodatkowych ćwiczeń:\n"
            "1. Wygenerowanie 3 zdań po polsku, które użytkownik musi przetłumaczyć na angielski. Zdania te muszą być naturalne i ich poprawne tłumaczenie na angielski musi zawierać dane słowo główne (Target word).\n"
            "2. Wygenerowanie 3 zdań po angielsku z luką '___' (dokładnie trzy podkreślenia), w którą należy wpisać słowo główne (Target word).\n\n"
            "Zasady:\n"
            "1. Podaj pytanie w języku polskim pytające o słowo o podobnym znaczeniu do słowa głównego, np. 'Wskaż słowo o podobnym znaczeniu do \"Compulsory\":'\n"
            "2. Wygeneruj dokładnie 3 opcje odpowiedzi. Każda opcja musi zawierać TYLKO angielskie słowo/frazę (BEZ żadnego polskiego tłumaczenia ani nawiasów w kluczu 'text').\n"
            "3. Dokładnie jedna z tych opcji musi być poprawną odpowiedzią (synonimem lub słowem o bardzo zbliżonym znaczeniu do Target word).\n"
            "4. Pozostałe dwie opcje (dystraktory) muszą mieć inne znaczenie.\n"
            "5. W 'extra_exercises' stwórz obiekt z dwoma kluczami:\n"
            "   - 'pl_to_en': lista dokładnie 3 obiektów, każdy z kluczami:\n"
            "       * 'sentence_pl': naturalne zdanie po polsku (str)\n"
            "       * 'correct_en': poprawne tłumaczenie na angielski zawierające słowo główne (str)\n"
            "   - 'en_blank': lista dokładnie 3 obiektów, każdy z kluczami:\n"
            "       * 'sentence_en': zdanie po angielsku z luką '___' w miejscu słowa głównego (str)\n"
            "       * 'correct_word': słowo główne, które należy wpisać w lukę (str)\n"
            "6. Zwróć strukturę w formacie JSON z kluczami:\n"
            "   - 'question': treść pytania (str)\n"
            "   - 'options': lista 3 obiektów, każdy z kluczami:\n"
            "       * 'text': (str)\n"
            "       * 'translation': (str, tłumaczenie tej opcji na polski)\n"
            "       * 'is_correct': (boolean)\n"
            "   - 'extra_exercises': obiekt z ćwiczeniami (jak wyżej)\n"
            "7. Odpowiedz wyłącznie poprawnym kodem JSON bez dodatkowych komentarzy czy formatowania markdown."
        )

        input_data = {
            "word": original,
            "translation": translated
        }

        user_prompt = json.dumps(input_data, ensure_ascii=False)

        ai_response = track_chat_completion(
            user_email=user_email,
            feature="quiz",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"}
        )

        content = ai_response.choices[0].message.content.strip()
        
        if content.startswith("```"):
            lines = content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            content = "\n".join(lines).strip()

        quiz_json = json.loads(content)
        
        # Zapisz w cache
        doc_ref.update({'quiz': quiz_json})

        return jsonify(quiz_json), 200
    except Exception as e:
        print(f"Error generating quiz: {e}")
        return jsonify({"error": f"Błąd generowania quizu i ćwiczeń: {str(e)}"}), 500


@app.route("/api/vocabulary/generate-exercise", methods=['POST'])
def generate_vocabulary_exercise():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json(silent=True) or {}
    words = data.get('words')
    single_word = data.get('word')
    if not words and single_word:
        words = [{'original': single_word.strip(), 'translated': ''}]

    if not words or not isinstance(words, list):
        return jsonify({"error": "Brak listy słów"}), 400

    try:
        # Prepare context
        words_str = ", ".join([f"{w.get('original', '')} ({w.get('translated', '')})" for w in words])
        system_prompt = (
            "Jesteś kreatywnym nauczycielem języka angielskiego. "
            "Twoim zadaniem jest stworzenie JEDNEGO ćwiczenia polegającego na przetłumaczeniu zdania z języka polskiego na angielski. "
            f"Masz do dyspozycji następujące słówka, które uczeń niedawno dodał do słownika:\n{words_str}\n\n"
            "Wybierz od 1 do 3 z tych słów. Następnie stwórz ciekawe, naturalnie brzmiące zdanie po polsku, którego optymalne angielskie tłumaczenie musi zawierać dokładnie te wybrane słowa (w odpowiedniej formie). "
            "Zwróć wynik jako obiekt JSON z następującymi polami:\n"
            "- 'target_words': lista słów kluczowych po angielsku, które zostały użyte w tłumaczeniu (w ich oryginalnej, bazowej formie z listy powyżej)\n"
            "- 'sentence_pl': utworzone zdanie po polsku do przetłumaczenia\n"
            "- 'correct_en': przykładowe poprawne tłumaczenie tego zdania na angielski używające target_words\n"
        )

        ai_response = track_chat_completion(
            user_email=user_email,
            feature="vocabulary_exercise",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "Wygeneruj ćwiczenie zgodnie z instrukcją."}
            ],
            max_tokens=300,
            temperature=0.7
        )

        content = ai_response.choices[0].message.content.strip()
        if content.startswith("```json"):
            content = content[7:]
            if content.endswith("```"):
                content = content[:-3]
        content = content.strip()
        
        exercise_json = json.loads(content)
        return jsonify(exercise_json), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"Error generating exercise: {e}", flush=True)
        return jsonify({"error": f"Błąd podczas generowania ćwiczenia: {str(e)}"}), 500


@app.route("/api/vocabulary/check-translation", methods=['POST'])
def check_translation():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json(silent=True) or {}
    target_word = data.get('target_word', '')
    sentence_pl = data.get('sentence_pl', '')
    correct_en = data.get('correct_en', '')
    user_translation = data.get('user_translation', '')

    if not target_word or not sentence_pl or not user_translation:
        return jsonify({"error": "Brakujące parametry"}), 400

    try:
        system_prompt = (
            "Jesteś życzliwym i profesjonalnym nauczycielem języka angielskiego.\n"
            "Oceń tłumaczenie użytkownika z języka polskiego na angielski.\n\n"
            f"Słowo kluczowe (Target word): {target_word}\n"
            f"Zdanie po polsku: {sentence_pl}\n"
            f"Oczekiwane tłumaczenie (wzorzec): {correct_en}\n"
            f"Tłumaczenie użytkownika: {user_translation}\n\n"
            "Zasady oceny:\n"
            "1. Tłumaczenie nie musi być identyczne z wzorcem. Angielski dopuszcza inne szyki i synonimy. Jeśli sens jest zachowany, uznaj za poprawne.\n"
            "2. Sprawdź, czy użytkownik użył słowa kluczowego (Target word) lub jego prawidłowo odmienionej formy. Jeśli słowo kluczowe zostało pominięte bez dobrego powodu leksykalnego, wskaż to.\n"
            "3. Zidentyfikuj ewentualne poważne (karygodne) błędy gramatyczne lub leksykalne i opisz je z szacunkiem.\n"
            "4. Zidentyfikuj drobne, akceptowalne odstępstwa (np. 'można też użyć...') i krótko je skomentuj.\n"
            "5. Zwróć wyłącznie poprawny obiekt JSON z polami:\n"
            "   - 'status': 'correct' (gdy jest w pełni poprawne/idealne), 'acceptable' (gdy jest zrozumiałe i poprawne, mimo drobnych odstępstw/literówek/szyku), 'incorrect' (gdy zawiera poważne błędy uniemożliwiające zaliczenie)\n"
            "   - 'feedback': ocena i krótki opis poprawności w języku polskim, na końcu którego ZAWSZE (niezależnie od tego, czy odpowiedź użytkownika jest w 100% poprawna, częściowo poprawna, czy błędna) dopiszesz najbardziej poprawną/standardową wersję tego zdania w nowej linii lub po kropce w formacie: 'Najbardziej poprawna wersja: [optymalne zdanie po angielsku].'\n"
        )

        ai_response = track_chat_completion(
            user_email=user_email,
            feature="check_translation",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Oceń: {user_translation}"}
            ],
            response_format={"type": "json_object"}
        )

        content = ai_response.choices[0].message.content.strip()
        result_json = json.loads(content)
        return jsonify(result_json), 200
    except Exception as e:
        print(f"Error checking translation: {e}")
        return jsonify({"error": f"Błąd sprawdzania tłumaczenia: {str(e)}"}), 500


FLUENCY_VALIDATION_CACHE = {}

@app.route("/api/fluency/validate", methods=['POST'])
def validate_fluency_word():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json(silent=True) or {}
    test_type = (data.get('type') or 'semantic').strip().lower()  # 'phonemic' or 'semantic'
    word = (data.get('word') or '').strip().lower()[:60]
    target = (data.get('target') or '').strip().lower()[:60]  # letter (np. 'k') lub category id ('tools')
    category_label = (data.get('category_label') or '').strip()[:100]
    language = (data.get('language') or 'en').strip().lower()[:10]

    if not word or not target:
        return jsonify({"valid": False, "reason": "Brakujące słowo lub cel", "word": word}), 400

    cache_key = f"{test_type}::{target}::{word}::{language}"
    if cache_key in FLUENCY_VALIDATION_CACHE:
        return jsonify(FLUENCY_VALIDATION_CACHE[cache_key]), 200

    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    if test_type == 'phonemic':
        # Sprawdzenie pierwszej litery
        first_char = word[0] if word else ''
        if first_char != target:
            res = {
                "valid": False,
                "reason": f"Słowo '{word}' nie zaczyna się na literę '{target.upper()}'",
                "word": word,
                "is_proper_noun": False
            }
            FLUENCY_VALIDATION_CACHE[cache_key] = res
            return jsonify(res), 200

        system_prompt = (
            "Jesteś precyzyjnym egzaminatorem neuropsychologicznym w teście płynności fonemicznej (dostęp leksykalny, ośrodek Broki).\n"
            f"Docelowa litera: '{target.upper()}'.\n"
            "Zadanie: Zbadaj słowo podane przez użytkownika w języku angielskim lub polskim.\n"
            "ZASADY TESTU FONEMICZNEGO:\n"
            "1. Słowo musi być autentycznym, istniejącym w słowniku wyrazem (rzeczownik, czasownik, przymiotnik, przysłówek itp.).\n"
            "2. IMIONA ORAZ NAZWY WŁASNE (ludzie, miasta, kraje, firmy, marki - np. Kamil, Kevin, Kraków, Polska, Nike) są w tym teście BEZWZGLĘDNIE ZAKAZANE. Jeśli to nazwa własna, ustaw 'is_proper_noun': true i 'valid': false.\n"
            "3. Zwróć wyłącznie poprawny obiekt JSON:\n"
            "{\n"
            "  \"valid\": true,\n"
            "  \"is_proper_noun\": false,\n"
            "  \"reason\": \"Krótki powód po polsku (max 1 zdanie)\",\n"
            "  \"normalized\": \"forma podstawowa słowa\"\n"
            "}"
        )
        user_prompt = f"Oceń słowo fonemiczne: '{word}' na literę '{target.upper()}'"

    else:
        # Płynność semantyczna
        system_prompt = (
            "Jesteś precyzyjnym egzaminatorem neuropsychologicznym w teście płynności semantycznej (wyszukiwanie pojęciowe w płacie skroniowym).\n"
            f"Kategoria docelowa: '{category_label}' (identyfikator: '{target}').\n"
            "Zadanie: Zbadaj czy podane słowo (w języku angielskim lub polskim) rzeczywiście i logicznie należy do tej kategorii pojęciowej.\n"
            "ZASADY TESTU SEMANTYCZNEGO:\n"
            "1. Słowo musi być obiektem, elementem, przedstawicielem lub pojęciem wchodzącym w skład tej kategorii.\n"
            "2. Jeśli słowo jest z zupełnie innej kategorii lub jest bezsensowne, ustaw 'valid': false.\n"
            "3. Zwróć wyłącznie poprawny obiekt JSON:\n"
            "{\n"
            "  \"valid\": true,\n"
            "  \"reason\": \"Krótki powód po polsku (np. 'Należy do kategorii narzędzia' lub 'Nie pasuje do tej kategorii')\",\n"
            "  \"normalized\": \"forma podstawowa słowa\"\n"
            "}"
        )
        user_prompt = f"Oceń czy słowo '{word}' należy do kategorii '{category_label}'"

    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature=f"fluency_{test_type}",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"},
            model_tier="cheap"
        )
        content = ai_response.choices[0].message.content.strip()
        result_json = json.loads(content)
        result_json["word"] = word
        if len(FLUENCY_VALIDATION_CACHE) > 5000:
            FLUENCY_VALIDATION_CACHE.clear()
        FLUENCY_VALIDATION_CACHE[cache_key] = result_json
        return jsonify(result_json), 200
    except Exception as e:
        print(f"Error in validate_fluency_word: {e}", flush=True)
        valid = True if test_type == 'semantic' else (word[0] == target)
        reason = "Zaakceptowano (weryfikacja lokalna)" if valid else f"Nie zaczyna się na '{target.upper()}'"
        return jsonify({"valid": valid, "reason": reason, "word": word, "normalized": word}), 200


# ### NOWY ENDPOINT: WYSYŁANIE SŁÓW Z NOTATNIKA NA E-MAIL ###
@app.route("/api/send-notebook-email", methods=['POST'])
def send_notebook_email():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "email")
    if not ok_q:
        return err_q

    data = request.get_json(silent=True) or {}
    recipient_email = (data.get('recipient_email') or '').strip()
    notebook_words = (data.get('notebook_words') or [])[:100] # Limit 100 słów na e-mail

    if not recipient_email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient_email) or not notebook_words:
        return jsonify({"error": "Poprawny adres e-mail odbiorcy i słowa z notatnika są wymagane."}), 400
    
    if not all([EMAIL_HOST, EMAIL_USERNAME, EMAIL_PASSWORD]):
        return jsonify({"error": "Brak konfiguracji poczty na serwerze (EMAIL_USERNAME/EMAIL_PASSWORD). Skonfiguruj zmienne w Cloud Run (GCP)."}), 400

    # Pobieranie przykładowych zdań od AI
    words_list = [entry.get('original', entry.get('word', '')) for entry in notebook_words]
    words_list = [w for w in words_list if w]
    
    examples_dict = {}
    if words_list:
        system_prompt = (
            "You are a helpful English tutor. For the given list of vocabulary words, "
            "provide exactly 2 example sentences for each word demonstrating its correct usage. "
            "Return the result STRICTLY as a JSON object where the keys are the original words and the values are lists of 2 strings (the sentences)."
            "\n\nExample Output:\n{\n  \"apple\": [\"I ate a red apple.\", \"She bought some apples at the store.\"]\n}"
        )
        user_prompt = "Words: " + ", ".join(words_list)
        try:
            output_data = query_deepseek_with_system(system_prompt, user_prompt)
            content = output_data['choices'][0]['message']['content'].strip()
            if content.startswith("```json"):
                content = content.split("```json", 1)[1]
            if content.endswith("```"):
                content = content.rsplit("```", 1)[0]
            content = content.strip()
            examples_dict = json.loads(content)
        except Exception as e:
            print(f"Error generating examples for email: {e}")

    frontend_url = data.get('frontend_url', 'http://localhost:3000').rstrip('/')


    # Tworzenie linku do gry w fiszki w aplikacji (Base64 UTF-8)
    try:
        words_for_link = []
        for entry in notebook_words:
            orig = entry.get('original', entry.get('word', '')).strip()
            trans = entry.get('translated', entry.get('translation', '')).strip()
            if orig:
                words_for_link.append({'original': orig, 'translated': trans})
        
        words_json = json.dumps(words_for_link)
        words_b64 = base64.b64encode(words_json.encode('utf-8')).decode('utf-8')
        import urllib.parse
        encoded_words = urllib.parse.quote(words_b64)
        play_url = f"{frontend_url}/?play_flashcards=true&words={encoded_words}"
    except Exception as e:
        print(f"Error encoding words for link: {e}")
        play_url = frontend_url

    # Generowanie czytelnych, nowoczesnych kart słówek w HTML kompatybilnym z e-mail
    list_html = ""
    for idx, entry in enumerate(notebook_words):
        original = entry.get('original', entry.get('word', 'Brak słowa'))
        translated = entry.get('translated', entry.get('translation', 'Brak tłumaczenia'))
        
        # Pobieranie przykładów
        examples = examples_dict.get(original)
        ex_section_html = ""
        if examples and isinstance(examples, list):
            ex_html = ""
            for ex in examples:
                ex_html += f"""
                <div style="font-size: 0.9rem; font-style: italic; color: #475569; margin-bottom: 6px; line-height: 1.4;">
                  • {ex}
                </div>
                """
            ex_section_html = f"""
            <div style="margin-top: 14px; padding: 10px 14px; background-color: #f8fafc; border-left: 4px solid #4f46e5; border-radius: 0 8px 8px 0;">
              <div style="font-size: 0.75rem; font-weight: 700; color: #64748b; text-transform: uppercase; margin-bottom: 6px; letter-spacing: 0.05em;">Przykłady użycia:</div>
              {ex_html}
            </div>
            """
        
        list_html += f"""
        <div style="margin-bottom: 20px; padding: 18px; border: 1px solid #e2e8f0; border-radius: 12px; background-color: #ffffff; box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.05);">
          <!-- Słowo angielskie -->
          <table style="width: 100%; border-collapse: collapse;">
            <tr>
              <td style="padding: 0; vertical-align: middle;">
                <span style="font-size: 1.3rem; font-weight: 700; color: #1e1b4b; display: inline-block;">{original}</span>
              </td>
              <td style="padding: 0; text-align: right; vertical-align: middle; width: 60px;">
                <span style="display: inline-block; background-color: #dbeafe; color: #1e40af; font-size: 0.75rem; font-weight: 700; padding: 4px 8px; border-radius: 6px; text-transform: uppercase; letter-spacing: 0.02em;">EN</span>
              </td>
            </tr>
          </table>
          
          <div style="margin: 8px 0; border-top: 1px solid #f1f5f9;"></div>
          
          <!-- Tłumaczenie polskie -->
          <table style="width: 100%; border-collapse: collapse;">
            <tr>
              <td style="padding: 0; vertical-align: middle;">
                <span style="font-size: 1.1rem; font-weight: 600; color: #4f46e5; display: inline-block;">{translated}</span>
              </td>
              <td style="padding: 0; text-align: right; vertical-align: middle; width: 60px;">
                <span style="display: inline-block; background-color: #f3e8ff; color: #6b21a8; font-size: 0.75rem; font-weight: 700; padding: 4px 8px; border-radius: 6px; text-transform: uppercase; letter-spacing: 0.02em;">PL</span>
              </td>
            </tr>
          </table>

          <!-- Przykłady użycia -->
          {ex_section_html}
        </div>
        """

    email_html = f"""
    <!DOCTYPE html>
    <html>
      <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Twoje słówka z notatnika AI English Buddy</title>
      </head>
      <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 20px; color: #334155; -webkit-font-smoothing: antialiased;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; border-radius: 16px; padding: 24px; box-shadow: 0 4px 10px rgba(0, 0, 0, 0.03); border: 1px solid #e2e8f0;">
          
          <!-- Nagłówek -->
          <div style="text-align: center; margin-bottom: 24px; background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); padding: 30px 20px; border-radius: 12px; color: #ffffff;">
            <div style="font-size: 2.5rem; margin-bottom: 10px;">📓</div>
            <h1 style="font-size: 1.6rem; font-weight: 800; margin: 0 0 8px 0; color: #ffffff; letter-spacing: -0.02em;">Twoje Słówka z Notatnika</h1>
            <p style="color: #e0e7ff; font-size: 0.95rem; margin: 0; opacity: 0.9;">AI English Buddy przygotował dla Ciebie podsumowanie i materiały do nauki.</p>
          </div>

          <!-- Przycisk do interaktywnej nauki -->
          <div style="text-align: center; margin: 24px 0; padding: 16px; background-color: #f1f5f9; border-radius: 12px;">
            <p style="color: #475569; font-size: 0.9rem; margin: 0 0 12px 0; font-weight: 500;">
              Chcesz poćwiczyć wymowę, zagrać w grę lub przetestować fiszki z animacjami?
            </p>
            <a href="{play_url}" target="_blank" style="display: inline-block; background-color: #4f46e5; color: #ffffff; text-decoration: none; padding: 12px 24px; font-weight: 700; border-radius: 8px; font-size: 0.95rem; box-shadow: 0 4px 6px -1px rgba(79, 70, 229, 0.25);">
              🚀 Uruchom interaktywne Fiszki w aplikacji
            </a>
          </div>

          <!-- Sekcja statyczna (lista słówek) -->
          <div style="margin: 30px 0;">
            <h2 style="font-size: 1.15rem; color: #1e293b; border-left: 4px solid #4f46e5; padding-left: 10px; margin-bottom: 15px;">
              📝 Pełna lista słówek i przykłady
            </h2>
            <div>
              {list_html}
            </div>
          </div>

          <!-- Stopka -->
          <div style="margin-top: 30px; border-top: 1px solid #e2e8f0; padding-top: 20px; text-align: center; font-size: 0.8rem; color: #94a3b8;">
            Wiadomość wygenerowana automatycznie przez AI English Buddy. Powodzenia w dalszej nauce!
          </div>

        </div>
      </body>
    </html>
    """

    msg = MIMEText(email_html, 'html', 'utf-8')
    msg['Subject'] = "Twoje słówka z notatnika AI English Buddy"
    msg['From'] = EMAIL_USERNAME
    msg['To'] = recipient_email

    try:
        with smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=15) as server:
            server.starttls() # Użyj TLS
            server.login(EMAIL_USERNAME, EMAIL_PASSWORD)
            server.send_message(msg)
        return jsonify({"message": "Słówka wysłane pomyślnie na e-mail."}), 200
    except smtplib.SMTPAuthenticationError as e:
        print(f"Błąd uwierzytelniania SMTP: {e}")
        return jsonify({"error": "Błąd logowania do poczty. Dla konta Gmail musisz użyć Hasła Aplikacji (App Password) zamiast zwykłego hasła."}), 400
    except Exception as e:
        print(f"Błąd podczas wysyłania e-maila: {e}")
        return jsonify({"error": f"Nie udało się wysłać e-maila: {str(e)}"}), 500


@app.route("/api/generate-summary", methods=['POST'])
def generate_summary():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
        
    data = request.get_json() or {}
    activity_log = data.get("activity_log", [])
    notebook_words = data.get("notebook_words", [])

    if not activity_log:
        return jsonify({"error": "Brak logów aktywności."}), 400

    system_prompt = (
        "You are an expert AI English tutor. Analyze the student's activity log "
        "and their saved notebook words from this session to generate a detailed learning analytics report in JSON format.\n\n"
        "Analyze the following points:\n"
        "1. Listening completeness: Look at 'listen_sentence' events. Check if all sentences in the text (from index 0 to total_sentences - 1) were played. "
        "Calculate the count of unique sentences listened to vs total_sentences, determine if the entire text was listened to, and write a brief Polish feedback.\n"
        "2. Engagement: Assess how actively they reviewed the text, translated words, asked for definitions, and added words. Count these events and write a short Polish evaluation.\n"
        "3. Pronunciation & Listening: Identify which specific words or phrases they listened to for correct pronunciation (look at 'listen_word_pronunciation' and 'practice' events). "
        "Also, analyze 'pronunciation_error' events where the user struggled to read the word correctly during reading practice. Combine these into 'pronunciation_drills'. Set 'was_mispronounced': true for items that had a pronunciation error, otherwise false. For each item in pronunciation_drills, include a Polish translation, a contextual example sentence, and the times_listened (or times_practiced) count.\n"
        "4. Vocabulary additions & gaps: List the words that were added to the notebook (events 'add_to_notebook'). "
        "Also, find words they translated or listened to multiple times but FORGOT to add to the notebook. List these in 'forgotten_words' with their translation, a professional example sentence, and a Polish reason why they should save it.\n\n"
        "Generate a JSON object with these EXACT keys:\n"
        "{\n"
        "  \"listening_analysis\": {\n"
        "    \"completed_entire_text\": true/false,\n"
        "    \"sentences_listened\": number,\n"
        "    \"total_sentences\": number,\n"
        "    \"feedback_pl\": \"...\"\n"
        "  },\n"
        "  \"engagement_analysis\": {\n"
        "    \"level\": \"Wysokie\"/\"Średnie\"/\"Niskie\",\n"
        "    \"dictionary_checks_count\": number,\n"
        "    \"saved_words_count\": number,\n"
        "    \"feedback_pl\": \"...\"\n"
        "  },\n"
        "  \"pronunciation_drills\": [\n"
        "    {\n"
        "      \"word\": \"...\",\n"
        "      \"translation\": \"...\",\n"
        "      \"example\": \"...\",\n"
        "      \"times_listened\": number,\n"
        "      \"was_mispronounced\": true/false\n"
        "    }\n"
        "  ],\n"
        "  \"vocabulary_analysis\": {\n"
        "    \"added_words\": [\"word1\", \"word2\"],\n"
        "    \"forgotten_words\": [\n"
        "      {\n"
        "        \"word\": \"...\",\n"
        "        \"translation\": \"...\",\n"
        "        \"example\": \"...\",\n"
        "        \"reason_pl\": \"Tłumaczyłeś to słowo 3 razy, ale nie zapisałeś w słowniku.\"\n"
        "      }\n"
        "    ]\n"
        "  }\n"
        "}\n\n"
        "Ensure your response is valid JSON and contains only the JSON structure. Do NOT add any preamble or markdown blocks."
    )

    user_prompt = f"Activity Log:\n{json.dumps(activity_log, indent=2)}\n\nNotebook Words:\n{json.dumps(notebook_words, indent=2)}"

    try:
        output_data = query_deepseek_with_system(system_prompt, user_prompt)
        content = output_data['choices'][0]['message']['content'].strip()
        
        # simple cleanup of markdown JSON wrapping
        if content.startswith("```json"):
            content = content.split("```json", 1)[1]
        if content.endswith("```"):
            content = content.rsplit("```", 1)[0]
        content = content.strip()
        
        summary_json = json.loads(content)
        return jsonify(summary_json), 200
    except json.JSONDecodeError as e:
        return jsonify({"error": "Nie udało się sparsować podsumowania w formacie JSON", "details": str(e), "raw": content}), 500
    except Exception as e:
        return jsonify({"error": f"Błąd generowania podsumowania: {e}"}), 500


@app.route("/api/send-summary-email", methods=['POST'])
def send_summary_email():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "email")
    if not ok_q:
        return err_q

    data = request.get_json(silent=True) or {}
    recipient_email = (data.get('recipient_email') or '').strip()
    summary = data.get('summary')

    if not recipient_email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient_email) or not summary:
        return jsonify({"error": "Poprawny adres e-mail odbiorcy i podsumowanie są wymagane."}), 400
    
    if not all([EMAIL_HOST, EMAIL_USERNAME, EMAIL_PASSWORD]):
        return jsonify({"error": "Brak konfiguracji poczty na serwerze (EMAIL_USERNAME/EMAIL_PASSWORD). Skonfiguruj zmienne w Cloud Run (GCP)."}), 400

    listening_data = summary.get("listening_analysis", {})
    engagement_data = summary.get("engagement_analysis", {})
    pronunciation_list = summary.get("pronunciation_drills", [])
    vocab_data = summary.get("vocabulary_analysis", {})
    added_words = vocab_data.get("added_words", [])
    forgotten_words = vocab_data.get("forgotten_words", [])

    email_html = f"""
    <html>
      <body style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #f8fafc; color: #1e293b; padding: 20px; line-height: 1.6;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; border-radius: 12px; border: 1px solid #e2e8f0; padding: 30px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
          <h2 style="color: #1a73e8; margin-top: 0; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px;">Podsumowanie Aktywności AI English Buddy</h2>
          
          <h3 style="color: #334155;">1. Analiza Przesłuchania Tekstu:</h3>
          <div style="background-color: #f1f5f9; border-left: 4px solid #1a73e8; padding: 15px; border-radius: 6px; margin-bottom: 20px;">
            <p style="margin: 0; font-weight: 500;">
              Odsłuchano: <strong>{listening_data.get('sentences_listened', 0)}</strong> z <strong>{listening_data.get('total_sentences', 0)}</strong> zdań.<br/>
              {listening_data.get('feedback_pl', '')}
            </p>
          </div>
          
          <h3 style="color: #334155;">2. Ocena Zaangażowania (Praca z Tekstem):</h3>
          <div style="background-color: #f1f5f9; border-left: 4px solid #15803d; padding: 15px; border-radius: 6px; margin-bottom: 20px;">
            <p style="margin: 0; font-weight: 500;">
              Poziom zaangażowania: <strong>{engagement_data.get('level', 'Średnie')}</strong><br/>
              Sprawdzenia w słowniku: <strong>{engagement_data.get('dictionary_checks_count', 0)}</strong><br/>
              Zapisane słówka: <strong>{engagement_data.get('saved_words_count', 0)}</strong><br/>
              {engagement_data.get('feedback_pl', '')}
            </p>
          </div>
    """

    if pronunciation_list:
        email_html += f"""
          <h3 style="color: #334155; margin-bottom: 15px;">3. Ćwiczona Wymowa i Odsłuch:</h3>
        """
        for item in pronunciation_list:
            was_mis = item.get('was_mispronounced', False)
            badge_html = ' <span style="background-color: #fee2e2; color: #b91c1c; font-size: 0.8rem; font-weight: 700; padding: 2px 8px; border-radius: 9999px; border: 1px solid #fca5a5; margin-left: 10px;">Słaba wymowa ⚠️</span>' if was_mis else ''
            email_html += f"""
              <div style="border: 1px solid #e2e8f0; border-radius: 8px; padding: 15px; margin-bottom: 15px; background-color: #fafafa;">
                <p style="margin: 2px 0; font-size: 1.1rem; font-weight: 700; color: #0f172a;">{item.get('word')}{badge_html}</p>
                <p style="margin: 2px 0; color: #1a73e8; font-weight: 600;">Tłumaczenie: {item.get('translation')}</p>
                <p style="margin: 6px 0; font-size: 0.95rem; color: #334155; background-color: #f1f5f9; padding: 8px; border-radius: 4px;">
                  <strong>Przykład użycia:</strong> <i>{item.get('example')}</i>
                </p>
                <p style="margin: 2px 0; font-size: 0.85rem; color: #64748b;">Krotność odsłuchu/ćwiczeń: {item.get('times_listened', 1)}</p>
              </div>
            """

    email_html += f"""
          <h3 style="color: #334155; margin-bottom: 15px;">4. Słownictwo i Luki w Nauce:</h3>
          <p style="margin: 6px 0;"><strong>Dodane do słownika:</strong> {', '.join(added_words) if added_words else 'Brak'}</p>
    """

    if forgotten_words:
        email_html += f"""
          <p style="margin: 12px 0 6px 0; font-weight: 700; color: #b91c1c;">Słówka, które warto zapisać (często sprawdzane, lecz pominięte):</p>
        """
        for item in forgotten_words:
            email_html += f"""
              <div style="border: 1px solid #fca5a5; border-radius: 8px; padding: 15px; margin-bottom: 15px; background-color: #fff5f5;">
                <p style="margin: 2px 0; font-size: 1.1rem; font-weight: 700; color: #991b1b;">{item.get('word')}</p>
                <p style="margin: 2px 0; color: #b91c1c; font-weight: 600;">Tłumaczenie: {item.get('translation')}</p>
                <p style="margin: 6px 0; font-size: 0.95rem; color: #334155; background-color: #ffffff; padding: 8px; border-radius: 4px; border: 1px solid #fee2e2;">
                  <strong>Przykład użycia:</strong> <i>{item.get('example')}</i>
                </p>
                <p style="margin: 6px 0 0 0; font-size: 0.9rem; color: #991b1b;">💡 <strong>Rekomendacja:</strong> {item.get('reason_pl')}</p>
              </div>
            """

    email_html += """
          <p style="text-align: center; font-size: 0.85rem; color: #94a3b8; margin-top: 30px; border-top: 1px solid #e2e8f0; padding-top: 15px;">
            Wiadomość wygenerowana automatycznie przez AI English Buddy. Powodzenia w dalszej nauce!
          </p>
        </div>
      </body>
    </html>
    """

    msg = MIMEText(email_html, 'html', 'utf-8')
    msg['Subject'] = "Podsumowanie Aktywności i Luki w Nauce - AI English Buddy"
    msg['From'] = EMAIL_USERNAME
    msg['To'] = recipient_email

    try:
        with smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=15) as server:
            server.starttls()
            server.login(EMAIL_USERNAME, EMAIL_PASSWORD)
            server.send_message(msg)
        return jsonify({"message": "Podsumowanie wysłane pomyślnie na e-mail."}), 200
    except smtplib.SMTPAuthenticationError as e:
        print(f"Błąd uwierzytelniania SMTP: {e}")
        return jsonify({"error": "Błąd logowania do poczty. Dla konta Gmail musisz użyć Hasła Aplikacji (App Password) zamiast zwykłego hasła."}), 400
    except Exception as e:
        print(f"Błąd wysyłania e-maila: {e}")
        return jsonify({"error": f"Nie udało się wysłać e-maila: {str(e)}"}), 500


@app.route("/api/analyze-grammar", methods=['POST'])
def analyze_grammar():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    data = request.get_json() or {}
    text = (data.get('text') or '').strip()[:8000]

    if not text:
        return jsonify({"error": "Tekst do analizy gramatycznej jest wymagany."}), 400

    try:
        grammar_prompt = f"""
        Jesteś ekspertem od gramatyki języka angielskiego i nauczycielem. Twoim zadaniem jest przeanalizowanie poniższego tekstu.
        Wyszukaj trzy różne, interesujące struktury gramatyczne lub czasy, które są użyte w tym tekście.
        Dla każdej struktury:
        1. Podaj jej nazwę (np. "Present Continuous", "Passive Voice", "Conditional Type 2").
        2. Wybierz *jedno* reprezentatywne zdanie z tekstu, które ją zawiera.
        3. Opisz krótko i jasno, czym jest ta struktura/czas i w jakich sytuacjach się jej używa, jakbyś tłumaczył to uczącej się osobie.

        Formatuj odpowiedź jako listę JSON, gdzie każdy element to obiekt z kluczami 'title', 'example_sentence', 'explanation'.

        Tekst do analizy:
        "{text}"

        Przykład formatu JSON (tylko dla jednego elementu, ma być ich 3):
        [
          {{
            "title": "Przykład Tytułu Gramatycznego",
            "example_sentence": "Przykład zdania z tekstu.",
            "explanation": "To jest wyjaśnienie danej struktury gramatycznej..."
          }}
        ]
        """
        
        # 1. Wywołaj DeepSeek i uzyskaj odpowiedź jako słownik Pythona
        deepseek_response = query_deepseek(grammar_prompt)
        
        # 2. Wyodrębnij faktyczną zawartość tekstową z odpowiedzi DeepSeek
        #    To jest string, który powinien zawierać JSON.
        raw_analysis_content = deepseek_response['choices'][0]['message']['content'].strip()
        
        # Możesz tu dodać logowanie, aby zobaczyć, co DeepSeek zwróciło jako string
        print("Raw AI analysis content:", raw_analysis_content)

        # 3. Teraz, gdy mamy string, możemy próbować parsować go jako JSON
        try:
            # Próbujemy znaleźć pierwszy i ostatni nawias kwadratowy, aby wyodrębnić czysty JSON
            start_index = raw_analysis_content.find('[')
            end_index = raw_analysis_content.rfind(']')
            if start_index != -1 and end_index != -1:
                json_string = raw_analysis_content[start_index : end_index + 1]
                grammar_analysis = json.loads(json_string)
            else:
                # Jeśli nie ma nawiasów kwadratowych, spróbuj parsować całość (mniej bezpieczne)
                grammar_analysis = json.loads(raw_analysis_content)
        except json.JSONDecodeError as e:
            print(f"Błąd parsowania JSON z DeepSeek: {raw_analysis_content}. Error: {e}")
            return jsonify({"error": "AI zwróciło nieprawidłowy format analizy gramatycznej.", "details": str(e), "raw_content": raw_analysis_content}), 500

        # Możesz tu dodać logowanie, aby zobaczyć sparsowany obiekt Pythona
        print("Parsed grammar analysis:", grammar_analysis)

        # Upewnij się, że grammar_analysis jest listą, tak jak oczekuje frontend
        if not isinstance(grammar_analysis, list):
             print(f"Oczekiwano listy, otrzymano: {type(grammar_analysis)}. Content: {grammar_analysis}")
             return jsonify({"error": "AI zwróciło analizę gramatyczną w nieoczekiwanym formacie (nie jest listą).", "content": grammar_analysis}), 500


        return jsonify(grammar_analysis), 200

    except requests.exceptions.RequestException as e:
        print(f"Błąd połączenia z DeepSeek API: {e}")
        return jsonify({"error": f"Błąd połączenia z serwerem AI: {e}"}), 500
    except Exception as e:
        print(f"Nieoczekiwany błąd podczas analizy gramatycznej: {e}")
        return jsonify({"error": f"Wystąpił nieoczekiwany błąd: {e}"}), 500
@app.route("/api/mastery-prepare", methods=['POST'])
def prepare_mastery_content():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q
    sub = get_user_subscription(user_email)
    if not sub.get("can_access_mastery"):
        return jsonify({
            "error": "PAYWALL_REQUIRED",
            "feature": "mastery",
            "message": "Moduł Mastery Path jest dostępny w pakiecie Pro i Intensive. Uaktualnij subskrypcję, aby odblokować pełny 3-etapowy trening historii!"
        }), 403

    data = request.get_json()
    text = data.get('text')

    if not text:
        return jsonify({"error": "Tekst jest wymagany."}), 400

    if "Section 1" in text and ("Polish Translation" in text or "Section 2" in text):
        s1_idx = text.find("Section 1")
        start = s1_idx + len("Section 1") if s1_idx != -1 else 0
        pt_idx = text.find("Polish Translation", start)
        s2_idx = text.find("Section 2", start)
        end = len(text)
        if pt_idx != -1:
            end = pt_idx
        elif s2_idx != -1:
            end = s2_idx
        clean_en = text[start:end].strip()
        if clean_en:
            text = clean_en

    try:
        # Prompt prosi AI o podział tekstu na zdania i tłumaczenie każdego z nich.
        mastery_prompt = f"""
        Objective: Split the following English text into logical, natural sentences and provide its HIGH-QUALITY Polish translation. Additionally, you will create a 'segments' array for each sentence.
        
        Rules:
        1. Split the text into a JSON list of objects.
        2. Each object MUST have "en" (original English sentence), "pl" (natural Polish translation), and "segments" (a list of string segments from that sentence).
        3. The Polish text must be encoded in UTF-8.
        4. CRITICAL RULES FOR 'segments' ARRAY:
           - NEVER split sentences randomly or at conjunctions.
           - ONLY split a sentence if it contains a comma (,). 
           - You MUST split strictly at the commas.
           - If a sentence does NOT contain any commas, do NOT split it at all. In that case, the 'segments' list MUST contain exactly one item (the entire original sentence).
        5. Do NOT split sentences on periods belonging to common abbreviations (such as Mr., Mrs., Ms., Dr., Prof., Sr., Jr., St., e.g., i.e., vs., a.m., p.m.). These must remain within their parent sentence.

        Text to analyze:
        "{text}"

        Output format:
        [
          {{
            "en": "Sentence 1", 
            "pl": "Zdanie 1", 
            "segments": ["Phrase 1", "Phrase 2"]
          }},
          ...
        ]
        
        Respond only with the JSON list.
        """
        
        deepseek_response = query_deepseek(mastery_prompt)
        raw_content = deepseek_response['choices'][0]['message']['content'].strip()
        
        # Oczyszczanie odpowiedzi
        start_index = raw_content.find('[')
        end_index = raw_content.rfind(']')
        if start_index != -1 and end_index != -1:
            json_string = raw_content[start_index : end_index + 1]
            mastery_data = json.loads(json_string)
        else:
            mastery_data = json.loads(raw_content)

        # Scalanie zdań, które zostały błędnie podzielone na skrótach (np. Mr., Dr.)
        if isinstance(mastery_data, list):
            abbreviations = ("mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "co", "corp", "inc", "ltd", "e.g", "i.e", "vs", "a.m", "p.m")
            
            def ends_with_abbrev_check(text):
                text_lower = text.lower().strip().rstrip(".")
                for abbrev in abbreviations:
                    if text_lower.endswith(abbrev):
                        start_idx = len(text_lower) - len(abbrev)
                        if start_idx == 0:
                            return True
                        char_before = text_lower[start_idx - 1]
                        if not char_before.isalnum():
                            return True
                return False

            merged_data = []
            i = 0
            while i < len(mastery_data):
                item = mastery_data[i]
                en_text = item.get("en", "").strip()
                
                ends_with_abbrev = ends_with_abbrev_check(en_text)
                while ends_with_abbrev and i + 1 < len(mastery_data):
                    i += 1
                    next_item = mastery_data[i]
                    en_text = en_text + " " + next_item.get("en", "").strip()
                    item["en"] = en_text
                    item["pl"] = item.get("pl", "").strip() + " " + next_item.get("pl", "").strip()
                    item["segments"] = item.get("segments", []) + next_item.get("segments", [])
                    ends_with_abbrev = ends_with_abbrev_check(en_text)
                
                merged_data.append(item)
                i += 1
            mastery_data = merged_data

        # ENFORCE STRICT COMMA SPLITTING
        if isinstance(mastery_data, list):
            for item in mastery_data:
                en_text = item.get("en", "").strip()
                if "," in en_text:
                    parts = en_text.split(",")
                    new_segments = []
                    for idx, part in enumerate(parts):
                        part = part.strip()
                        if not part:
                            continue
                        # Dołącz przecinek do wszystkich części oprócz ostatniej, żeby utrzymać sens interpunkcyjny
                        if idx < len(parts) - 1:
                            new_segments.append(part + ",")
                        else:
                            new_segments.append(part)
                    item["segments"] = new_segments
                else:
                    item["segments"] = [en_text]

        return jsonify(mastery_data), 200

    except Exception as e:
        print(f"Błąd przygotowania Mastery Path: {e}")
        return jsonify({"error": f"Błąd serwera AI: {e}"}), 500

@app.route('/api/mastery-evaluate', methods=['POST'])
def evaluate_mastery():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "stt")
    if not ok_q:
        return err_q
    sub = get_user_subscription(user_email)
    if not sub.get("can_access_mastery"):
        return jsonify({
            "error": "PAYWALL_REQUIRED",
            "feature": "mastery",
            "message": "Moduł Mastery Path jest dostępny w pakiecie Pro i Intensive. Uaktualnij subskrypcję, aby korzystać z oceny wymowy!"
        }), 403

    client_transcription = request.form.get('transcription', '').strip()
    original_text = request.form.get('target_text', '').strip()
    stt_transcription = ""

    # Zawsze transkrybuj przesłane pełne nagranie audio, aby uniknąć uciętych fraz z przeglądarkowego Web Speech API.
    if 'audio' in request.files:
        audio_file = request.files['audio']
        try:
            audio_data = audio_file.read()
            if audio_data and len(audio_data) > 500:
                print(f"Sending full audio to STT (Gemini/HF)... Size: {len(audio_data)} bytes", flush=True)
                stt_transcription = transcribe_audio_bytes(
                    audio_data,
                    mime_type=get_audio_content_type(audio_file),
                    user_email=user_email,
                    feature="mastery_evaluate_stt"
                ).strip()
                print(f"Server STT result: '{stt_transcription}' (client hint: '{client_transcription}')", flush=True)
        except Exception as e:
            print(f"Server STT connection/processing error: {e}", flush=True)
            if not client_transcription:
                return jsonify({"error": "Transcription service communication failure.", "details": str(e)}), 500

    # Wybierz pełniejszą transkrypcję (domyślnie serwerowe pełne audio, chyba że klient zebrał wyraźnie więcej pasujących słów)
    transcription = stt_transcription or client_transcription
    if stt_transcription and client_transcription:
        target_tokens = set(re.findall(r"[a-zA-Z0-9']+", original_text.lower()))
        stt_tokens = re.findall(r"[a-zA-Z0-9']+", stt_transcription.lower())
        client_tokens = re.findall(r"[a-zA-Z0-9']+", client_transcription.lower())
        if target_tokens:
            stt_matches = sum(1 for t in stt_tokens if t in target_tokens)
            client_matches = sum(1 for t in client_tokens if t in target_tokens)
            if client_matches >= stt_matches + 2 and len(client_tokens) > len(stt_tokens):
                transcription = client_transcription
        elif len(client_tokens) > len(stt_tokens) + 2:
            transcription = client_transcription

    if not transcription:
        if 'audio' not in request.files:
            return jsonify({"error": "No audio file or transcription text provided."}), 400
        return jsonify({"error": "No speech detected. Please speak louder or closer to the mic."}), 400

    print(f"Final chosen transcription for Mastery evaluation: '{transcription}'", flush=True)

    try:
        # 2. Ewaluacja przez AI
        evaluation_prompt = f"""
        Objective: Briefly evaluate the student's pronunciation of the target sentence.
        Target: "{original_text}"
        Transcription: "{transcription}"

        Instructions:
        1. Keep the feedback concise and to the point. No long paragraphs.
        2. Provide a score from 0 to 100 based on the match.
        3. Be lenient and ignore punctuation, capitalization, or spacing differences (e.g., "Hubert," matches "hubert").
        4. Be highly forgiving of minor Speech-to-Text (STT) transcriber mistakes, similar-sounding words, names, or homophones (e.g. if the user says "Hubert" but it is transcribed as "Schubert", or "heard" as "her", do not penalize them or list them as errors if they are phonetically close).
        5. Under "tip": Write a brief general opinion and characterization of the reading (in Polish, 1-2 short sentences max).
        6. Under "corrections": Point out only significant, actual pronunciation errors or words that were completely omitted. Do not mention minor STT quirks or punctuation. If perfect or has only minor STT quirks, write "Brak błędów".
        7. Under "mispronounced_words": Provide a JSON array of strings containing the exact English words from the Target sentence that were mispronounced or omitted by the user. If none, return [].

        Respond in JSON format:
        {{
          "score": 85,
          "transcription": "...",
          "corrections": "...",
          "tip": "...",
          "mispronounced_words": ["word1", "word2"]
        }}
        """
        
        if not client:
             print("OpenAI/DeepSeek client is not initialized.")
             return jsonify({"error": "AI Evaluation service is currently unavailable (missing API key)."}), 500

        print(f"Starting AI evaluation for: {original_text[:20]}...")
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="mastery_evaluate",
            messages=[{"role": "user", "content": evaluation_prompt}],
            response_format={"type": "json_object"}
        )
        
        print("DeepSeek responded. Parsing JSON...")
        raw_json = ai_response.choices[0].message.content.strip()
        
        # Clean markdown code blocks if any
        if raw_json.startswith("```"):
            lines = raw_json.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_json = "\n".join(lines).strip()
            
        result = json.loads(raw_json)
        
        # Zapewnij obecność oryginalnej transkrypcji
        if "transcription" not in result or not result["transcription"]:
            result["transcription"] = transcription
            
        print("Mastery evaluation complete.")
        return jsonify(result)

    except Exception as e:
        print(f"CRITICAL ERROR in evaluate_mastery: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500

def clean_tts_text(text):
    if not text:
        return ""
    # Strip markdown bold/italics symbols
    cleaned = re.sub(r'\*+', '', text)
    cleaned = re.sub(r'\_+', '', text)
    # Strip outer or leftover parens / brackets if they surround the segment
    cleaned = re.sub(r'^[\(\[\{]+|[\)\]\}]+$', '', cleaned.strip())
    # Clean multiple whitespace
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned

def is_polish(text):
    if not text or not text.strip():
        return False
        
    common_pl = {
        'jest', 'na', 'to', 'się', 'w', 'z', 'o', 'i', 'po', 'jak', 'tak', 'nie', 'dla', 'do', 'od', 'za', 'ze', 'co', 'tym', 'też', 'proszę', 'przetłumacz', 'napisz', 'powtórz', 'zdanie', 'słowo', 'dobrze', 'źle', 'poprawnie', 'polsku', 'angielsku', 'języku',
        'gdy', 'rozpoczyna', 'druga', 'połowa', 'lipca', 'poświęcenie', 'czasu', 'planowanie', 'finansów', 'osobistych', 'wysoce', 'skutecznym', 'sposobem', 'zredukowanie', 'stresu', 'zbudowanie', 'długoterminowego', 'bezpieczeństwa',
        'ale', 'albo', 'lub', 'czy', 'że', 'aby', 'żeby', 'jeśli', 'jeżeli', 'ponieważ', 'dlatego', 'kiedy', 'gdzie', 'dlaczego', 'jaki', 'jaka', 'jakie', 'który', 'która', 'które', 'jego', 'jej', 'ich', 'może', 'móc', 'musieć', 'chcieć',
        'ja', 'ty', 'on', 'ona', 'ono', 'my', 'wy', 'oni', 'one', 'mnie', 'mi', 'cię', 'ci', 'go', 'mu', 'nam', 'wam', 'im', 'ten', 'ta', 'te', 'tam', 'tu', 'tutaj', 'wtedy', 'teraz', 'dzisiaj', 'jutro', 'wczoraj', 'zawsze', 'nigdy', 'często', 'rzadko', 'bardzo', 'dużo', 'mało', 'wszystko', 'nic', 'każdy', 'żaden',
        'lekcja', 'ćwiczenie', 'pytanie', 'odpowiedź', 'przykład', 'rozmowa', 'lektor', 'język', 'słownik', 'gramatyka', 'wymowa', 'tekst', 'artykuł', 'opowiadanie', 'historia', 'temat', 'poziom', 'słowa', 'zwróć', 'uwagę', 'pamiętaj', 'warto', 'należy', 'trzeba', 'można', 'podczas', 'oraz', 'albo', 'lub', 'czyli', 'więc'
    }
    common_en = {
        'is', 'the', 'a', 'an', 'and', 'to', 'in', 'on', 'of', 'for', 'with', 'you', 'your', 'i', 'me', 'my', 'that', 'this', 'it', 'was', 'were', 'have', 'has', 'had', 'english', 'translate', 'sentence', 'word', 'say', 'how',
        'as', 'second', 'half', 'july', 'begins', 'dedicating', 'time', 'planning', 'personal', 'finances', 'highly', 'effective', 'way', 'reduce', 'stress', 'build', 'long', 'term', 'security',
        'but', 'or', 'if', 'when', 'where', 'why', 'what', 'who', 'whom', 'whose', 'which', 'because', 'so', 'then', 'than', 'while', 'although', 'though', 'until', 'unless', 'since', 'about', 'between', 'into', 'through', 'during', 'before', 'after', 'above', 'below', 'from', 'up', 'down', 'out', 'off', 'over', 'under', 'again', 'further',
        'he', 'she', 'we', 'they', 'him', 'her', 'us', 'them', 'his', 'hers', 'ours', 'theirs', 'its', 'these', 'those', 'here', 'there', 'now', 'today', 'tomorrow', 'yesterday', 'always', 'never', 'often', 'rarely', 'very', 'much', 'many', 'more', 'most', 'some', 'any', 'no', 'all', 'both', 'each', 'few', 'other', 'another',
        'can', 'could', 'will', 'would', 'shall', 'should', 'may', 'might', 'must', 'do', 'does', 'did', 'done', 'am', 'are', 'been', 'being', 'get', 'got', 'make', 'made', 'take', 'took', 'see', 'saw', 'come', 'came', 'go', 'went', 'know', 'knew', 'think', 'thought', 'look', 'want', 'give', 'use', 'find', 'tell', 'ask', 'work', 'seem', 'feel', 'try', 'leave', 'call', 'visited', 'professor', 'city', 'country', 'world', 'famous', 'during', 'who', 'which', 'what', 'where'
    }
    
    words = re.findall(r'\b[a-zA-ZżźćńółęąśŻŹĆŃÓŁĘĄŚ]+\b', text.lower())
    if not words:
        return False
        
    pl_count = sum(1 for w in words if w in common_pl)
    en_count = sum(1 for w in words if w in common_en)
    
    # 1. If we have English function words and zero/less Polish function words, it is definitely English (even if there are Polish surnames/diacritics!)
    if en_count > pl_count:
        return False
    if pl_count > en_count:
        return True
        
    # 2. If function word counts are equal (e.g. both 0 or both 1), check diacritics and morphological patterns
    has_pl_diacritics = bool(re.search(r'[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]', text))
    if has_pl_diacritics and en_count == 0:
        return True
        
    pl_patterns = r'(sz|cz|dz|rz|ch|ów|ymi|ach|ami|ego|emu|ych|ie|ka|ek|cy|ny|na|ne|gi|ski|ska)\b'
    en_patterns = r'(th|sh|ing|ed|ly|tion|sion|ous|ful|ment|ight|ould|there|where|er|est)\b'
    
    pl_score = len(re.findall(pl_patterns, text.lower()))
    en_score = len(re.findall(en_patterns, text.lower()))
    
    return pl_score > en_score

def convert_quotes_to_asterisks(text):
    pattern = r'(\s|^)\'([^\'\n]+)\'(?=\s|$|[,.:;?!])'
    return re.sub(pattern, r'\1*\2*', text)

def detect_primary_language(text):
    if not text or not text.strip():
        return "en"
    return "pl" if is_polish(text) else "en"

def split_text_by_language(text):
    if not text or not text.strip():
        return []
        
    overall_lang = detect_primary_language(text)
    
    segments = []
    def add_segment(text_val, lang_val):
        clean_val = clean_tts_text(text_val)
        if not clean_val or not re.search(r'\w', clean_val):
            if segments and clean_val:
                segments[-1] = (segments[-1][0] + " " + clean_val, segments[-1][1])
            return
            
        if segments and segments[-1][1] == lang_val:
            segments[-1] = (segments[-1][0] + " " + clean_val, lang_val)
        else:
            segments.append((clean_val, lang_val))

    # Check if this looks like a vocabulary item: e.g. "buzzword - modne hasło" (short text with a dash where left & right have different languages)
    if (" - " in text or " — " in text or " – " in text) and len(text.split()) <= 15:
        parts = re.split(r'\s+[\-\—\–]\s+', text, maxsplit=1)
        if len(parts) == 2:
            left_lang = detect_primary_language(parts[0])
            right_lang = detect_primary_language(parts[1])
            if left_lang != right_lang:
                add_segment(parts[0], left_lang)
                add_segment(parts[1], right_lang)
                return segments

    # Check for parentheses/brackets (e.g., Section 2 "Polish phrase (English phrase)")
    pattern = r'(\([^\)]+\)|\[[^\]]+\]|[^\(\)\[\]]+)'
    raw_chunks = re.findall(pattern, text)
    
    for chunk in raw_chunks:
        if not chunk or not chunk.strip():
            continue
            
        chunk_stripped = chunk.strip()
        is_wrapper = (
            (chunk_stripped.startswith('(') and chunk_stripped.endswith(')')) or
            (chunk_stripped.startswith('[') and chunk_stripped.endswith(']'))
        )
        
        if is_wrapper:
            inner_text = re.sub(r'^[\(\[]+|[\)\]]+$', '', chunk_stripped).strip()
            if inner_text:
                inner_lang = detect_primary_language(inner_text)
                add_segment(inner_text, inner_lang)
        else:
            segment_lang = detect_primary_language(chunk_stripped)
            add_segment(chunk, segment_lang)
            
    return segments

def split_text_by_tags(text):
    if "[PL]" not in text and "[EN]" not in text:
        return split_text_by_language(text)
        
    parts = re.split(r'(\[PL\]|\[EN\])', text)
    segments = []
    current_lang = "en"
    
    for part in parts:
        if part == "[PL]":
            current_lang = "pl"
        elif part == "[EN]":
            current_lang = "en"
        else:
            cleaned = clean_tts_text(part)
            if cleaned:
                if segments and segments[-1][1] == current_lang:
                    segments[-1] = (segments[-1][0] + " " + cleaned, current_lang)
                else:
                    segments.append((cleaned, current_lang))
                
    return segments

def get_voice_pair(selected_voice):
    en_voice = "en-US-BrianNeural"
    pl_voice = "pl-PL-MarekNeural"
    
    if "pl-PL" in selected_voice:
        pl_voice = selected_voice
        if "Zofia" in selected_voice:
            en_voice = "en-US-AriaNeural"
        else:
            en_voice = "en-US-BrianNeural"
    else:
        en_voice = selected_voice
        is_female = any(x in selected_voice.lower() for x in ["aria", "emma", "sonia", "zofia", "female"])
        if is_female:
            pl_voice = "pl-PL-ZofiaNeural"
        else:
            pl_voice = "pl-PL-MarekNeural"
            
    return en_voice, pl_voice

gcp_tts_client = None
try:
    from google.cloud import texttospeech
    gcp_tts_client = texttospeech.TextToSpeechClient()
    print("Google Cloud Text-to-Speech client successfully initialized.", flush=True)
except Exception as e_gcp_init:
    print(f"Google Cloud TTS client init note: {e_gcp_init}", flush=True)

def generate_openai_tts_bytes(text_to_speak, voice_name="en-US-BrianNeural"):
    if openai_client:
        try:
            openai_voice = "onyx"
            if "Brian" in voice_name or "Marek" in voice_name or "Guy" in voice_name:
                openai_voice = "onyx"
            elif "Jenny" in voice_name or "Emma" in voice_name or "Aria" in voice_name or "Zofia" in voice_name:
                openai_voice = "nova"
            
            response = openai_client.audio.speech.create(
                model="tts-1",
                voice=openai_voice,
                input=text_to_speak
            )
            data = response.read()
            if data and len(data) > 100:
                print(f"OpenAI TTS generated fallback audio ({openai_voice})", flush=True)
                return data
        except Exception as e_oa:
            print(f"OpenAI TTS fallback error: {e_oa}", flush=True)
    return b""

def generate_gtts_bytes(text_to_speak, voice_name="en-US-BrianNeural"):
    try:
        from gtts import gTTS
        lang = 'pl' if ('pl-PL' in voice_name or 'Marek' in voice_name or 'Zofia' in voice_name) else 'en'
        fp = io.BytesIO()
        tts = gTTS(text=text_to_speak, lang=lang)
        tts.write_to_fp(fp)
        return fp.getvalue()
    except Exception as e_gtts:
        print(f"gTTS fallback error: {e_gtts}", flush=True)
        return b""

def generate_gcp_male_tts_bytes(text_to_speak, voice_name="en-US-BrianNeural", user_email=None):
    if gcp_tts_client and user_email:
        ok_gcp, _ = enforce_user_ai_quota(user_email, "gcp_tts")
        if ok_gcp:
            try:
                from google.cloud import texttospeech
                is_pl = ('pl-PL' in voice_name or 'Marek' in voice_name or 'Zofia' in voice_name)
                gcp_voice_name = "pl-PL-Wavenet-B" if is_pl else "en-US-Neural2-D"
                lang_code = "pl-PL" if is_pl else "en-US"
                
                s_input = texttospeech.SynthesisInput(text=text_to_speak)
                s_voice = texttospeech.VoiceSelectionParams(language_code=lang_code, name=gcp_voice_name)
                s_audio_config = texttospeech.AudioConfig(
                    audio_encoding=texttospeech.AudioEncoding.MP3,
                    speaking_rate=1.0
                )
                response = gcp_tts_client.synthesize_speech(
                    request={'input': s_input, 'voice': s_voice, 'audio_config': s_audio_config}
                )
                if response.audio_content and len(response.audio_content) > 100:
                    print(f"Google Cloud TTS generated male voice audio ({gcp_voice_name})", flush=True)
                    log_api_usage(
                        user_email=user_email,
                        service="gcp_tts",
                        feature="tts_fallback",
                        model=gcp_voice_name,
                        quantity=len(text_to_speak)
                    )
                    return response.audio_content
            except Exception as e_gcp:
                print(f"Google Cloud TTS error: {e_gcp}, falling back...", flush=True)

    gtts_audio = generate_gtts_bytes(text_to_speak, voice_name)
    if gtts_audio and len(gtts_audio) > 100:
        return gtts_audio

    return b""

async def get_edge_audio_with_retry(text_to_speak, primary_voice="en-US-BrianNeural"):
    # Stały, jednolity lektor w całej aplikacji — nie zmieniamy głosu w trakcie kolejnych zdań!
    target_voice = primary_voice or "en-US-BrianNeural"
    for attempt in range(3):
        try:
            communicate = edge_tts.Communicate(text_to_speak, target_voice)
            audio_data = b""
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_data += chunk["data"]
            if audio_data and len(audio_data) > 100:
                return audio_data
        except Exception as e_edge:
            print(f"Edge TTS error for voice '{target_voice}' (attempt {attempt + 1}): {e_edge}", flush=True)
            await asyncio.sleep(0.12)
                
    return b""

TTS_MEMORY_CACHE = {}
TTS_CACHE_MAX_ITEMS = 1500

def get_cached_tts(voice, text):
    key = f"{voice}:::{text.strip()}"
    return TTS_MEMORY_CACHE.get(key)

def set_cached_tts(voice, text, base64_data):
    if not base64_data:
        return
    key = f"{voice}:::{text.strip()}"
    if len(TTS_MEMORY_CACHE) >= TTS_CACHE_MAX_ITEMS:
        try:
            first_key = next(iter(TTS_MEMORY_CACHE))
            del TTS_MEMORY_CACHE[first_key]
        except Exception:
            pass
    TTS_MEMORY_CACHE[key] = base64_data

def generate_tts_base64(text, voice="en-US-BrianNeural", ai_mode="free", user_email=None):
    if not text:
        return ""
    text = str(text)[:2000]

    if "Neural" not in voice:
        voice = "en-US-BrianNeural"

    # Fast in-memory cache check for instant sentence playback
    cached_audio = get_cached_tts(voice, text)
    if cached_audio:
        return cached_audio

    if not user_email:
        user_email = get_user_from_request()

    if user_email:
        sub = get_user_subscription(user_email)
        # Pakiet Starter (Free): wymuszenie ekonomicznego modelu (Edge TTS zamiast płatnych)
        if sub.get("tier") == "starter":
            ai_mode = "free"

    print(f"DEBUG TTS: Input text = '{text}', voice = '{voice}'", flush=True)
    
    # If the text does not contain bilingual tags, synthesize it in one go with the requested voice
    if "[PL]" not in text and "[EN]" not in text:
        full_clean_text = clean_tts_text(text)
        if not full_clean_text:
            return ""
        
        print(f"DEBUG TTS: Synthesizing plain text with voice '{voice}'", flush=True)
        
        if ai_mode == "openai_full" and openai_client and "pl-PL" not in voice:
            try:
                openai_voice = "onyx"
                if "Brian" in voice or "Marek" in voice or "Guy" in voice:
                    openai_voice = "onyx"
                elif "Jenny" in voice or "Emma" in voice or "Aria" in voice:
                    openai_voice = "nova"
                    
                response = openai_client.audio.speech.create(
                    model="tts-1",
                    voice=openai_voice,
                    input=full_clean_text
                )
                audio_data = response.read()
                log_api_usage(
                    user_email=user_email,
                    service="openai",
                    feature="tts",
                    model="tts-1",
                    quantity=len(full_clean_text)
                )
                return base64.b64encode(audio_data).decode('utf-8')
            except Exception as e:
                print(f"OpenAI TTS error, falling back to GCP/Edge TTS: {e}", flush=True)
                
        try:
            data = asyncio.run(get_edge_audio_with_retry(full_clean_text, voice))
            if not data:
                data = generate_gcp_male_tts_bytes(full_clean_text, voice, user_email=user_email)
            b64_out = base64.b64encode(data).decode('utf-8') if data else ""
            if b64_out:
                set_cached_tts(voice, text, b64_out)
            return b64_out
        except Exception as e:
            print(f"Error generating TTS in single helper: {e}, using GCP male fallback...", flush=True)
            data = generate_gcp_male_tts_bytes(full_clean_text, voice, user_email=user_email)
            b64_out = base64.b64encode(data).decode('utf-8') if data else ""
            if b64_out:
                set_cached_tts(voice, text, b64_out)
            return b64_out

    # Otherwise, split by tags
    en_voice, pl_voice = get_voice_pair(voice)
    parts = re.split(r'(\[PL\]|\[EN\])', text)
    segments = []
    current_lang = "en"
    for part in parts:
        if part == "[PL]":
            current_lang = "pl"
        elif part == "[EN]":
            current_lang = "en"
        else:
            cleaned = clean_tts_text(part)
            if cleaned:
                if segments and segments[-1][1] == current_lang:
                    segments[-1] = (segments[-1][0] + " " + cleaned, current_lang)
                else:
                    segments.append((cleaned, current_lang))

    # Multi-language bilingual synthesis! Synthesize each segment with its exact native voice.
    async def get_segment_audio(segment_text, segment_voice):
        print(f"DEBUG TTS: Synthesizing segment '{segment_text}' with voice '{segment_voice}'", flush=True)
        if ai_mode == "openai_full" and openai_client and "en-US" in segment_voice:
            try:
                openai_voice = "onyx"
                if "Brian" in segment_voice or "Marek" in segment_voice or "Guy" in segment_voice:
                    openai_voice = "onyx"
                elif "Jenny" in segment_voice or "Emma" in segment_voice or "Aria" in segment_voice:
                    openai_voice = "nova"
                
                response = openai_client.audio.speech.create(
                    model="tts-1",
                    voice=openai_voice,
                    input=segment_text
                )
                audio_data = response.read()
                log_api_usage(
                    user_email=user_email,
                    service="openai",
                    feature="tts",
                    model="tts-1",
                    quantity=len(segment_text)
                )
                return audio_data
            except Exception as e:
                print(f"OpenAI TTS segment error: {e}, falling back to Edge/GCP TTS...", flush=True)
                
        data = await get_edge_audio_with_retry(segment_text, segment_voice)
        if data:
            return data
            
        return generate_gcp_male_tts_bytes(segment_text, segment_voice, user_email=user_email)
        
    async def get_all_audio():
        tasks = []
        for segment_text, lang in segments:
            v = pl_voice if lang == "pl" else en_voice
            tasks.append(get_segment_audio(segment_text, v))
        results = await asyncio.gather(*tasks)
        return b"".join(results)

    try:
        data = asyncio.run(get_all_audio())
        if not data:
            data = generate_gcp_male_tts_bytes(text, voice, user_email=user_email)
        b64_out = base64.b64encode(data).decode('utf-8') if data else ""
        if b64_out:
            set_cached_tts(voice, text, b64_out)
        return b64_out
    except Exception as e:
        print(f"Error generating TTS in bilingual helper: {e}, using GCP male fallback...", flush=True)
        data = generate_gcp_male_tts_bytes(text, voice, user_email=user_email)
        b64_out = base64.b64encode(data).decode('utf-8') if data else ""
        if b64_out:
            set_cached_tts(voice, text, b64_out)
        return b64_out

@app.route("/api/tts", methods=['GET', 'POST'])
def get_tts_audio():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    if request.method == 'POST':
        data = request.get_json() or {}
        text = (data.get("text") or "").strip()[:2000]
        voice = (data.get("voice") or "en-US-BrianNeural").strip()
    else:
        text = (request.args.get("text") or "").strip()[:2000]
        voice = (request.args.get("voice") or "en-US-BrianNeural").strip()

    if not text:
        return jsonify({"error": "Brak parametru text"}), 400

    cached_audio = get_cached_tts(voice if "Neural" in voice else "en-US-BrianNeural", text)
    if cached_audio:
        return jsonify({"audio_base64": cached_audio})

    ok_q, err_q = enforce_user_ai_quota(user_email, "tts")
    if not ok_q:
        return err_q

    base64_data = generate_tts_base64(text, voice, user_email=user_email)
    if not base64_data:
        return jsonify({"error": "Błąd generowania mowy"}), 500
    set_cached_tts(voice, text, base64_data)
    return jsonify({"audio_base64": base64_data})

@app.route("/api/stories/generate-questions", methods=['POST'])
def generate_story_questions():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    data = request.get_json() or {}
    story_text = data.get("text", "").strip()
    if not story_text:
        return jsonify({"error": "Brak tekstu opowiadania"}), 400

    prompt = f"""
    Based on the following story, write exactly 3 simple comprehension questions in English.
    The questions should test if the user understood the main events or details of the story.
    
    Story:
    "{story_text}"
    
    Respond ONLY with a JSON array containing the questions, using the exact key "question". No markdown formatting or extra text.
    Example:
    [
      {{"question": "Who was the main character?"}},
      {{"question": "What did they find in the forest?"}},
      {{"question": "Why were they happy at the end?"}}
    ]
    """

    if not client:
        return jsonify({"error": "Serwis AI nie jest dostępny (brak klucza API)."}), 500

    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="story_questions",
            messages=[{"role": "user", "content": prompt}]
        )
        raw_content = ai_response.choices[0].message.content.strip()
        if raw_content.startswith("```"):
            lines = raw_content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_content = "\n".join(lines).strip()

        questions = json.loads(raw_content)
        if isinstance(questions, dict) and "questions" in questions:
            questions = questions["questions"]
        elif isinstance(questions, dict):
            for val in questions.values():
                if isinstance(val, list):
                    questions = val
                    break
        
        if not isinstance(questions, list):
             questions = [{"question": questions.get("question", "What is the story about?")}]
             
        formatted_questions = []
        for i, q in enumerate(questions):
            q_text = q.get("question", "") if isinstance(q, dict) else str(q)
            formatted_questions.append({"id": i + 1, "question": q_text})

        return jsonify(formatted_questions)
    except Exception as e:
        print(f"Error generating questions: {e}")
        return jsonify({"error": f"Błąd generowania pytań: {str(e)}"}), 500

@app.route("/api/stories/evaluate-answer", methods=['POST'])
def evaluate_story_answer():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    question = request.form.get('question', '').strip()
    story_text = request.form.get('story_text', '').strip()
    transcription = request.form.get('transcription', '').strip()

    if not question or not story_text:
        return jsonify({"error": "Pytanie i tekst opowiadania są wymagane."}), 400

    if not transcription:
        if 'audio' not in request.files:
            return jsonify({"error": "Brak pliku audio lub gotowej transkrypcji."}), 400

        audio_file = request.files['audio']

        try:
            audio_data = audio_file.read()
            transcription = transcribe_audio_bytes(
                audio_data,
                mime_type=get_audio_content_type(audio_file),
                user_email=user_email,
                feature="story_evaluate_answer_stt"
            )
            if not transcription:
                return jsonify({"error": "Nie wykryto mowy. Spróbuj mówić głośniej."}), 400
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"Whisper processing error: {e}")
            return jsonify({"error": f"Błąd komunikacji z serwisem transkrypcji mowy: {str(e)}"}), 500

    prompt = f"""
    You are an English teacher evaluating a student's answer to a comprehension question about a story.
    
    Story:
    "{story_text}"
    
    Question:
    "{question}"
    
    Student's Answer (Speech-to-Text Transcription):
    "{transcription}"
    
    Instructions:
    1. Decide if the answer is factually correct and makes sense based on the story.
    2. Provide a score from 0 to 100 representing how correct and well-expressed the answer is.
    3. Write a brief feedback/explanation in Polish (1-2 sentences) under the key "feedback".
       - If the student used Polish words/expressions (because they didn't know the English equivalent), present the correct English translation in this feedback (e.g. "Zauważyłem, że użyłeś słowa 'samochód', po angielsku to 'car'.").
    4. Check the Student's Answer for any Polish words or expressions:
       - If you detect any Polish words/phrases, identify them and translate them to the correct English words/expressions.
       - List all such insertions in the 'polish_insertions' JSON field.
    5. Respond ONLY with a valid JSON object. Do NOT include markdown code blocks or extra characters.
    
    Example format:
    {{
      "is_correct": true,
      "score": 90,
      "feedback": "Twoja odpowiedź jest poprawna i dobrze sformułowana. Świetna robota!",
      "polish_insertions": [
        {{
          "polish": "Polish word/phrase",
          "english": "English translation"
        }}
      ]
    }}
    
    If there are no Polish words detected in the student's answer, set "polish_insertions" to an empty list [].
    """

    if not client:
        return jsonify({"error": "AI Evaluation service is currently unavailable."}), 500

    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="story_evaluate_answer", model_tier="advanced",
            messages=[{"role": "user", "content": prompt}]
        )
        raw_json = ai_response.choices[0].message.content.strip()
        if raw_json.startswith("```"):
            lines = raw_json.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_json = "\n".join(lines).strip()

        result = json.loads(raw_json)
        result["transcription"] = transcription

        # Automatically save detected Polish insertions into user's Vocabulary database
        insertions = result.get("polish_insertions", [])
        if insertions and isinstance(insertions, list) and db is not None:
            try:
                for item in insertions:
                    polish_word = item.get("polish", "").strip()
                    english_word = item.get("english", "").strip()
                    if polish_word and english_word:
                        # Check if duplicate exists for this user
                        query = db.collection('vocabulary').where('user_email', '==', user_email).where('original', '==', english_word)
                        existing = query.limit(1).get()
                        
                        duplicate_found = False
                        for doc in existing:
                            duplicate_found = True
                            # If translation changed, update it
                            if doc.to_dict().get('translated') != polish_word:
                                db.collection('vocabulary').document(doc.id).update({'translated': polish_word})
                            break
                        
                        if not duplicate_found:
                            new_entry = {
                                'user_email': user_email,
                                'original': english_word,
                                'translated': polish_word,
                                'story_id': 'evaluate-answer',
                                'timestamp': firestore.SERVER_TIMESTAMP
                            }
                            db.collection('vocabulary').add(new_entry)
                            print(f"Automatically saved vocabulary insertion from evaluate-answer: {english_word} -> {polish_word}")
            except Exception as vocab_err:
                print(f"Error automatically saving vocabulary insertion from evaluate-answer: {vocab_err}")

        return jsonify(result)
    except Exception as e:
        print(f"Error evaluating answer: {e}")
        return jsonify({"error": f"Błąd oceny odpowiedzi przez AI: {str(e)}"}), 500

@app.route("/api/stories/chat-next", methods=['POST'])
def chat_next():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    story_text = request.form.get('story_text', '').strip()
    history_str = request.form.get('history', '[]').strip()
    transcription = request.form.get('transcription', '').strip()

    try:
        history = json.loads(history_str)
    except Exception as e:
        return jsonify({"error": "Błędny format historii czatu."}), 400

    if not story_text:
        return jsonify({"error": "Tekst opowiadania jest wymagany."}), 400

    if not transcription and 'audio' in request.files:
        audio_file = request.files['audio']
        try:
            audio_file.seek(0)
            transcription = transcribe_audio_bytes(
                audio_file.read(),
                mime_type=get_audio_content_type(audio_file),
                user_email=user_email,
                feature="story_chat_next_stt"
            )
            print(f"DEBUG chat-next: Transcription = '{transcription}'")
        except Exception as e:
            print(f"STT error in chat-next: {e}")

    # Usunięcie typowych halucynacji Whisper dla ciszy/szumów
    whisper_hallucinations = [
        "dziękuję", "dziękuję.", "dziękuję za uwagę", "dziękuję za uwagę.", 
        "dziękuję za obejrzenie", "dziękuję za obejrzenie.", "napisy stworzone przez", 
        "napisy", "dzięki", "dzięki za obejrzenie"
    ]
    if transcription.lower().strip() in whisper_hallucinations:
        transcription = ""

    if 'audio' in request.files and not transcription:
        bot_response = "I didn't quite catch that, but don't worry! I'm here and ready to help you practice your English about this story whenever you're ready."
        return jsonify({
            "user_evaluation": None,
            "bot_response": bot_response,
            "transcription": ""
        })

    system_prompt = f"""
    You are an encouraging and professional English tutor holding a voice-based conversation with a student about a specific reading text.
    
    STRICT CONSTRAINTS & GROUNDING (MUST FOLLOW AT ALL TIMES):
    1. MANDATORY STORY FAMILIARITY & BOUNDARY: Read and thoroughly familiarize yourself with the selected story text below. Refer ONLY to the content, facts, events, and characters of this specific reading text. DO NOT invent new stories, external topics, or hallucinate facts outside this text ("Bez wymyślania nowych treści"). If the student asks what the text is about, give a clear, accurate summary of the story text below.
    2. TARGET TERMS MUST BE IN ENGLISH: You are an ENGLISH tutor teaching ENGLISH to a Polish speaker. Any target term tested, quizzed, or discussed MUST ALWAYS BE THE ENGLISH WORD (e.g., "What does the English word 'sourdough' mean?", "How would you use 'puzzled' in a sentence?"). NEVER ask questions using Polish words as target terms (e.g. NEVER ask "Co oznacza zbieracz?", NEVER quiz Polish terms). Polish translations may ONLY be given as helpful hints/meanings FOR the English target term.
    3. PRIORITIZE SAVED UNKNOWN VOCABULARY: Prioritize testing the student on ENGLISH words from their saved notebook and story vocabulary. Progress through words sequentially turn by turn.
    
    Story context:
    "{story_text}"
    
    Instructions:
    1. If this is the start of the conversation (student has not answered anything yet), greet them briefly and ask a simple, engaging question about the story.
    2. If the student has answered a question (provided in 'Student\'s Answer'), evaluate their answer:
       - Grade their answer from 0 to 100 based on correctness and grammar.
       - Provide a short feedback/explanation (in English, 1-2 sentences) about their answer.
    3. Formulate your verbal response ('bot_response') in English. Keep it concise, warm, and natural (1-3 sentences max).
       - First, give brief encouragement/correction on their previous answer (e.g. "Excellent! That's correct.", "Not quite, actually...").
       - Second, ask the next comprehension question about the story.
    4. POLISH WORDS / INSERTIONS (VERY IMPORTANT):
       - Check the 'Student\'s Answer' for any Polish words or expressions (which means the student didn't know the English word and inserted Polish instead).
       - If you detect any Polish words or phrases:
         - Identify them and translate them to the correct English words/expressions.
         - In your 'bot_response', make sure to politely present the correct English translation (e.g., "I noticed you used 'chleb', which is 'bread' in English.").
         - List all such insertions in the 'polish_insertions' JSON field.
    5. Respond ONLY with a valid JSON object. Do NOT include markdown code blocks or extra characters.
    
    JSON format structure:
    {{
      "user_evaluation": {{
        "score": 85,
        "is_correct": true,
        "feedback": "..."
      }},
      "bot_response": "...",
      "polish_insertions": [
        {{
          "polish": "Polish word/phrase",
          "english": "English translation"
        }}
      ]
    }}
    
    If it's the start (no user answer), set "user_evaluation" to null and "polish_insertions" to an empty list [].
    If there are no Polish words detected in the student's answer, set "polish_insertions" to an empty list [].
    """

    user_prompt = f"Chat History:\n"
    for msg in history:
        role = "Student" if msg.get("sender") == "user" else "Tutor"
        user_prompt += f"{role}: {msg.get('text')}\n"

    if transcription:
        user_prompt += f"Latest Student's Answer: \"{transcription}\"\n"
    else:
        user_prompt += "Latest Student's Answer: (None, this is the start)\n"

    if not client:
        return jsonify({"error": "AI client is currently unavailable."}), 500

    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="story_chat_next", model_tier="advanced",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
        )
        raw_json = ai_response.choices[0].message.content.strip()
        if raw_json.startswith("```"):
            lines = raw_json.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_json = "\n".join(lines).strip()

        result = json.loads(raw_json)
        result["transcription"] = transcription
        result["user_transcription"] = transcription

        # Automatically save detected Polish insertions into user's Vocabulary database in background
        insertions = result.get("polish_insertions", [])
        def save_vocabulary_chat_next_bg(u_email, u_insertions):
            if db is None or not u_insertions or not isinstance(u_insertions, list):
                return
            try:
                for item in u_insertions:
                    polish_word = item.get("polish", "").strip()
                    english_word = item.get("english", "").strip()
                    if polish_word and english_word:
                        query = db.collection('vocabulary').where('user_email', '==', u_email).where('original', '==', english_word)
                        existing = query.limit(1).get()
                        
                        duplicate_found = False
                        for doc in existing:
                            duplicate_found = True
                            if doc.to_dict().get('translated') != polish_word:
                                db.collection('vocabulary').document(doc.id).update({'translated': polish_word})
                            break
                        
                        if not duplicate_found:
                            new_entry = {
                                'user_email': u_email,
                                'original': english_word,
                                'translated': polish_word,
                                'story_id': 'chat-story',
                                'timestamp': firestore.SERVER_TIMESTAMP
                            }
                            db.collection('vocabulary').add(new_entry)
                            print(f"Automatically saved vocabulary insertion from chat-story: {english_word} -> {polish_word}")
            except Exception as vocab_err:
                print(f"Error automatically saving vocabulary insertion from chat-story: {vocab_err}")

        threading.Thread(target=save_vocabulary_chat_next_bg, args=(user_email, insertions)).start()

        return jsonify(result)
    except Exception as e:
        print(f"Error in chat-next: {e}")
        return jsonify({"error": f"Błąd komunikacji z serwisem AI: {str(e)}"}), 500

@app.route("/api/chat-free", methods=['POST'])
def chat_free():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    history_str = request.form.get('history', '[]').strip()
    transcription = request.form.get('transcription', '').strip()
    voice = request.form.get('voice', 'en-US-BrianNeural').strip()
    ai_mode = request.form.get('ai_mode', 'free').strip()
    story_title = request.form.get('story_title', '').strip()
    story_text = request.form.get('story_text', '').strip()
    exercise_type = request.form.get('exercise_type', '').strip()

    if ai_mode in ['openai_full', 'hybrid']:
        try:
            user_ref = db.collection('users').document(user_email).get()
            if user_ref.exists:
                user_data = user_ref.to_dict()
                access_field = "access_hybrid" if ai_mode == "hybrid" else "access_openai_full"
                if not user_data.get(access_field, False):
                    return jsonify({
                        "error": f"Brak uprawnień do korzystania z trybu {ai_mode}. Poproś administratora o dostęp."
                    }), 403
        except Exception as e:
            print(f"Error checking mode permission: {e}")

    try:
        history = json.loads(history_str)
    except Exception as e:
        return jsonify({"error": "Błędny format historii czatu."}), 400

    print(f"DEBUG chat-free: files={list(request.files.keys())}, form={list(request.form.keys())}, transcription='{transcription}', voice='{voice}', ai_mode='{ai_mode}'", flush=True)

    client_transcription = transcription
    stt_transcription = ""

    if 'audio' in request.files:
        audio_file = request.files['audio']
        print("DEBUG chat-free: Found 'audio' in request.files", flush=True)
        try:
            audio_file.seek(0)
            audio_data = audio_file.read()
            print(f"DEBUG chat-free: Read {len(audio_data)} bytes of audio data", flush=True)
            stt_transcription = transcribe_audio_bytes(
                audio_data,
                mime_type=get_audio_content_type(audio_file),
                user_email=user_email,
                feature="chat_free_stt"
            )
            print(f"DEBUG chat-free: Server STT = '{stt_transcription}' (client hint: '{client_transcription}')", flush=True)
        except Exception as e:
            print(f"STT error in chat-free: {e}", flush=True)

    transcription = stt_transcription or client_transcription

    # Usunięcie typowych halucynacji Whisper dla ciszy/szumów
    whisper_hallucinations = [
        "dziękuję", "dziękuję.", "dziękuję za uwagę", "dziękuję za uwagę.", 
        "dziękuję za obejrzenie", "dziękuję za obejrzenie.", "napisy stworzone przez", 
        "napisy", "dzięki", "dzięki za obejrzenie"
    ]
    if transcription.lower().strip() in whisper_hallucinations:
        transcription = ""

    if 'audio' in request.files and not transcription:
        bot_response = "I didn't quite catch that, but don't worry! I'm here and ready to help you practice your English whenever you're ready. Feel free to speak when you are ready."
        print(f"DEBUG chat-free: Pre-generating TTS base64 for fallback voice '{voice}'...", flush=True)
        audio_base64 = generate_tts_base64(bot_response, voice=voice, ai_mode=ai_mode, user_email=user_email)
        return jsonify({
            "user_evaluation": None,
            "bot_response": bot_response,
            "transcription": "",
            "audio_base64": audio_base64
        })

    system_prompt = """
    You are an encouraging and professional English tutor. You are holding a voice-based conversation with a student.
    
    Instructions:
    1. REACT DIRECTLY & MAINTAIN CONTINUITY:
       - You MUST directly react and respond to what the student says in 'Student's Answer'.
       - Treat the conversation as a single, continuous thread. Keep logical flow and refer back to previous things said when appropriate. Do NOT make generic or disconnected remarks.
       - If the student is trying to translate a sentence or answer a question, evaluate their response and react to it directly.
    2. SPEAK IN ENGLISH & EXPLICITLY CORRECT POLISH INSERTIONS:
       - Your 'bot_response' and 'feedback' MUST be written in English. Do NOT write full sentences or explanations in Polish in 'bot_response'.
       - HOWEVER, whenever the student inserts any Polish word or expression into their English speech (e.g. "I went to sklep" or "My szef was late"), briefly quote the Polish word and explicitly give the natural English equivalent and full phrasing in your 'bot_response' (e.g. "Good try! Instead of 'sklep', in English you say 'a shop' or 'a store' — so you can say: 'I went to the store.'").
       - Never use language tags like [PL] or [EN].
    3. MANAGE TOPICS & AVOID GETTING STUCK:
       - Balance deep diving into a topic with conversation progression. Do NOT drill down or stay on a single topic/question for too long.
       - If the exchange on the current topic has gone on for 2-3 turns (check 'Chat History'), or if the conversation is stalling, smoothly suggest a transition to a new related topic or ask a new interesting question in English to keep the conversation fresh.
    4. REAL-TIME CORRECTIONS & feedback:
       - Actively analyze the quality of the student's answer for correctness, grammar, naturalness, vocabulary usage, and any Polish words/insertions.
       - Politely provide feedback and corrections directly in your 'bot_response' in English (e.g., "Instead of X, you should say Y to sound more natural.", "You might also say Z to express this beautifully."). Give them practical tips to enrich their speech.
       - Keep your 'bot_response' to 2-4 sentences max so it remains appropriate for a voice conversation.
       - Grade their answer from 0 to 100 based on correctness and grammar.
       - Provide a short, structured feedback/explanation (in English, 1-2 sentences) under 'feedback' detailing the grammar correction, Polish-to-English word replacement, or suggestions.
    5. POLISH WORDS / INSERTIONS (MANDATORY VOICE CORRECTION + SAVING):
       - The student is a Polish native speaker learning English. If they mix any Polish words or expressions into 'Student's Answer' (even if phonetically transcribed or slightly misspelled), ALWAYS catch every single one, gently correct it out loud in 'bot_response' by giving the natural English translation and full corrected phrase, AND also add each translated item to BOTH 'polish_insertions' and 'vocabulary_additions' (with 'original' as the English word/phrase and 'translated' as the Polish word).
    6. AUTOMATIC VOCABULARY SAVING:
       - Identify any language troubles, grammatical errors (e.g., if user said 'goed', correct to 'went'), or newly suggested English words/expressions you introduced.
       - List ALL these items in the 'vocabulary_additions' JSON field. These will be automatically saved to the student's notebook.
       - Each entry in 'vocabulary_additions' must have:
         - 'original': the correct English word, phrase, or corrected expression (e.g. 'went' or 'sustainable development').
         - 'translated': the Polish translation/explanation of the correction or word (e.g. 'poszedł/poszłam (poprawka z goed)' or 'zrównoważony rozwój').
    7. Respond ONLY with a valid JSON object. Do NOT include markdown code blocks or extra characters.
    
    JSON format structure:
    {
      "user_evaluation": {
        "score": 85,
        "is_correct": true,
        "feedback": "..."
      },
      "bot_response": "...",
      "polish_insertions": [
        {
          "polish": "Polish word/phrase",
          "english": "English translation"
        }
      ],
      "vocabulary_additions": [
        {
          "original": "English corrected word/phrase",
          "translated": "Polish translation/explanation"
        }
      ]
    }
    
    If it's the start (no user answer), set "user_evaluation" to null, "polish_insertions" to [], and "vocabulary_additions" to [].
    If there are no errors, insertions, or new vocabulary suggestions, set their respective lists to [].
    """

    if story_title and story_text:
        if exercise_type == 'small_talk':
            exercise_guide = "CASUAL EVERYDAY SMALL TALK: Conduct a relaxed, warm everyday English conversation. Ask about the student's day, routine, hobbies, weather, and feelings. Keep turns short (1-2 sentences) and encouraging."
        elif exercise_type == 'travel_roleplay':
            exercise_guide = "TRAVEL & TRIP PLANNING: Roleplay and discuss planning a trip to Kraków. Practice travel vocabulary, asking for directions, sightseeing spots, and recommendations. Keep turns concise (1-2 sentences)."
        elif exercise_type == 'vocabulary_quiz':
            exercise_guide = "VOCABULARY PRACTICE & QUIZ: Focus exclusively on testing and practicing key ENGLISH vocabulary, idioms, and phrases taken directly from this story (or saved notebook vocabulary). Always state target terms in ENGLISH. Progress sequentially through target words turn by turn. Do NOT quiz Polish words or outside text."
        elif exercise_type == 'story_discussion':
            exercise_guide = "STORY DISCUSSION & KNOWLEDGE CHECK: Discuss ONLY the plot, character decisions, turning points, and themes present in this story. Demonstrate full mastery of story facts. If asked what the story is about, summarize the story facts."
        elif exercise_type == 'roleplay':
            exercise_guide = "ROLE-PLAY: Engage in an interactive role-play based strictly on the characters and situations in the story. Stay in character according to story facts."
        elif exercise_type == 'summary_challenge':
            exercise_guide = "SUMMARY CHALLENGE: Guide the student to summarize or retell the story in their own words. Check accuracy against story facts and praise fluency."
        elif exercise_type == 'comprehension_qa':
            exercise_guide = "COMPREHENSION Q&A: Ask clear, specific questions about key events and details directly mentioned in the story to check understanding. Ask one question at a time."
        elif exercise_type == 'grammar_context':
            exercise_guide = "GRAMMAR IN CONTEXT: Focus on sentence patterns and grammar structures from the story. Encourage the student to use them in conversation."

        # Fetch user's saved unknown vocabulary for this story/text if user is authenticated
        saved_vocab_str = ""
        if user_email:
            try:
                vocab_docs = db.collection('vocabulary').where('user_email', '==', user_email).stream()
                matching_saved = []
                story_lower = story_text.lower()
                for vd in vocab_docs:
                    vdata = vd.to_dict()
                    orig = (vdata.get('original') or '').strip()
                    trans = (vdata.get('translated') or '').strip()
                    if orig and (orig.lower() in story_lower or vdata.get('story_id') == request.form.get('story_id')):
                        matching_saved.append(f"- ENGLISH TARGET WORD: \"{orig}\" (Polish translation hint: \"{trans}\")")
                if matching_saved:
                    saved_vocab_str = "\n    STUDENT'S SAVED UNKNOWN VOCABULARY FOR THIS STORY (NOTEBOOK):\n    " + "\n    ".join(matching_saved) + "\n"
            except Exception as ve:
                print(f"Error fetching saved vocab for chat-free: {ve}")

        system_prompt += f"""

    STRICT CONSTRAINTS & GROUNDING (MUST FOLLOW AT ALL TIMES):
    1. MANDATORY STORY FAMILIARITY & BOUNDARY: You must thoroughly familiarize yourself with the selected reading text ("{story_title}") provided below. Refer ONLY to the content, facts, events, and characters of this specific reading text. DO NOT invent new stories, external topics, or hallucinate facts outside this text ("Bez wymyślania nowych treści"). If the student asks what the story is about, give an accurate summary of the text below.
    2. TARGET TERMS MUST BE IN ENGLISH: You are an ENGLISH tutor teaching ENGLISH to a Polish speaker. The target terms to be tested, quizzed, or practiced MUST ALWAYS BE THE ENGLISH WORDS (e.g. "Do you know what 'sourdough' means?", "How would you use 'puzzled' in a sentence?"). NEVER ask questions using Polish words as the target term (e.g. NEVER ask "Co oznacza zbieracz?", NEVER quiz Polish terms). Polish translations may ONLY be given as helpful hints/meanings FOR the English target term.
    3. MULTI-TURN SEQUENTIAL PROGRESSION: In vocabulary exercises, progress sequentially through the target ENGLISH words turn by turn. Never stop after just 1 word.

    SELECTED STORY CONTEXT:
    Story Title: "{story_title}"
    {saved_vocab_str}Story Content:
    \"\"\"
    {story_text}
    \"\"\"

    EXERCISE FOCUS:
    {exercise_guide}
    """

    user_prompt = "Chat History:\n"
    for msg in history:
        role = "Student" if msg.get("sender") == "user" else "Tutor"
        user_prompt += f"{role}: {msg.get('text')}\n"

    if transcription:
        user_prompt += f"Latest Student's Answer: \"{transcription}\"\n"
    else:
        user_prompt += "Latest Student's Answer: (None, this is the start)\n"

    # Model wybierany przez wspólny łańcuch dostawców (AI_PROVIDER, domyślnie Gemini) z automatycznym
    # przełączaniem na zapasowych dostawców. Poziom "cheap" (Flash-Lite) zapewnia niskie opóźnienie
    # w rozmowie głosowej (odpowiednik wcześniej używanego gpt-4o-mini).
    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="chat_free", model_tier="cheap",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
        )
        raw_json = ai_response.choices[0].message.content.strip()
        if raw_json.startswith("```"):
            lines = raw_json.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_json = "\n".join(lines).strip()

        result = json.loads(raw_json)
        result["transcription"] = transcription

        # Automatically save detected Polish insertions and vocabulary additions into user's Vocabulary database in background
        insertions = result.get("polish_insertions", [])
        vocab_additions = result.get("vocabulary_additions", [])
        
        def save_vocabulary_chat_free_bg(u_email, u_insertions, u_additions):
            if db is None:
                return
            # 1. Save Polish insertions
            if u_insertions and isinstance(u_insertions, list):
                try:
                    for item in u_insertions:
                        polish_word = item.get("polish", "").strip()
                        english_word = item.get("english", "").strip()
                        if polish_word and english_word:
                            query = db.collection('vocabulary').where('user_email', '==', u_email).where('original', '==', english_word)
                            existing = query.limit(1).get()
                            
                            duplicate_found = False
                            for doc in existing:
                                duplicate_found = True
                                if doc.to_dict().get('translated') != polish_word:
                                    db.collection('vocabulary').document(doc.id).update({'translated': polish_word})
                                break
                            
                            if not duplicate_found:
                                new_entry = {
                                    'user_email': u_email,
                                    'original': english_word,
                                    'translated': polish_word,
                                    'story_id': 'chat-free',
                                    'timestamp': firestore.SERVER_TIMESTAMP
                                }
                                db.collection('vocabulary').add(new_entry)
                                print(f"Automatically saved vocabulary insertion: {english_word} -> {polish_word}", flush=True)
                except Exception as vocab_err:
                    print(f"Error automatically saving vocabulary insertion: {vocab_err}", flush=True)

            # 2. Save general vocabulary additions and corrections
            if u_additions and isinstance(u_additions, list):
                try:
                    for item in u_additions:
                        english_word = item.get("original", "").strip()
                        polish_explanation = item.get("translated", "").strip()
                        if english_word and polish_explanation:
                            query = db.collection('vocabulary').where('user_email', '==', u_email).where('original', '==', english_word)
                            existing = query.limit(1).get()
                            
                            duplicate_found = False
                            for doc in existing:
                                duplicate_found = True
                                if doc.to_dict().get('translated') != polish_explanation:
                                    db.collection('vocabulary').document(doc.id).update({'translated': polish_explanation})
                                break
                            
                            if not duplicate_found:
                                new_entry = {
                                    'user_email': u_email,
                                    'original': english_word,
                                    'translated': polish_explanation,
                                    'story_id': 'chat-free',
                                    'timestamp': firestore.SERVER_TIMESTAMP
                                }
                                db.collection('vocabulary').add(new_entry)
                                print(f"Automatically saved vocabulary addition/correction: {english_word} -> {polish_explanation}", flush=True)
                except Exception as vocab_err:
                    print(f"Error automatically saving vocabulary addition: {vocab_err}", flush=True)

        threading.Thread(target=save_vocabulary_chat_free_bg, args=(user_email, insertions, vocab_additions)).start()

        # Generate TTS audio on the backend to reduce latency
        bot_reply_text = result.get("bot_response", "")
        if bot_reply_text:
            print(f"DEBUG chat-free: Pre-generating TTS base64 for voice '{voice}' and mode '{ai_mode}'...", flush=True)
            result["audio_base64"] = generate_tts_base64(bot_reply_text, voice=voice, ai_mode=ai_mode, user_email=user_email)
            # Clean up the tags for the UI display
            cleaned_reply_text = bot_reply_text.replace("[PL]", "").replace("[EN]", "")
            # Merge any double spaces resulting from tag removal
            cleaned_reply_text = re.sub(r'\s+', ' ', cleaned_reply_text).strip()
            result["bot_response"] = cleaned_reply_text
        else:
            result["audio_base64"] = ""

        return jsonify(result)
    except Exception as e:
        print(f"Error in chat-free: {e}")
        return jsonify({"error": f"Błąd komunikacji z serwisem AI: {str(e)}"}), 500

@app.route("/api/chat-free/summary", methods=['POST'])
def generate_chat_summary():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "llm")
    if not ok_q:
        return err_q

    data = request.get_json() or {}
    history = (data.get("history") or [])[:100]

    if not history:
        return jsonify({"error": "Brak historii rozmowy do podsumowania."}), 400

    system_prompt = """
    You are an expert AI English tutor. Analyze the student's voice chat conversation history to generate a detailed learning summary in JSON format.
    
    Tasks:
    1. Overall Score: calculate an average score (0-100) based on their evaluated answers. If no scores are available, estimate one.
    2. Issues to reinforce (Zagadnienia do utrwalenia): identify expressions, grammar, or phrasings where the student struggled, made mistakes, or used Polish wtrącenia.
       For each issue, provide:
       - "original": the student's original sentence (with the mistake or awkward phrasing).
       - "corrected": the correct or improved/enriched alternative.
       - "explanation_pl": a brief explanation in Polish explaining the issue and how to improve.
    3. Session Vocabulary: list the key English vocabulary words or Polish insertions that were translated/corrected during this session.
       For each item, include:
       - "word": the English word/phrase.
       - "translation": the Polish translation.
    4. General feedback: write a warm, encouraging general feedback in Polish (feedback_pl).
    
    JSON format structure:
    {
      "average_score": 85,
      "feedback_pl": "...",
      "issues": [
        {
          "original": "...",
          "corrected": "...",
          "explanation_pl": "..."
        }
      ],
      "vocabulary": [
        {
          "word": "...",
          "translation": "..."
        }
      ]
    }
    
    Ensure your response is valid JSON and contains only the JSON structure. Do NOT add markdown blocks or extra characters.
    """

    user_prompt = f"Chat History:\n{json.dumps(history, indent=2, ensure_ascii=False)}"

    try:
        ai_response = track_chat_completion(
            user_email=user_email,
            feature="chat_free_summary",
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
        )
        content = (ai_response.choices[0].message.content or "").strip()
        if content.startswith("```"):
            lines = content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            content = "\n".join(lines).strip()

        try:
            summary_json = json.loads(content)
        except json.JSONDecodeError:
            json_match = re.search(r'\{[\s\S]*\}', content)
            if not json_match:
                raise
            summary_json = json.loads(json_match.group(0))
        return jsonify(summary_json), 200
    except Exception as e:
        err_msg = str(e)
        print(f"Error generating chat summary: {err_msg}", flush=True)
        if _is_transient_ai_error(err_msg):
            return jsonify({
                "error": "Serwery AI Google są chwilowo przeciążone (503). Odczekaj chwilę i kliknij „Ponów podsumowanie”."
            }), 503
        return jsonify({"error": f"Błąd generowania podsumowania czatu: {err_msg}"}), 500


def create_gemini_ephemeral_token(api_key, model="gemini-2.5-flash-native-audio-latest"):
    """Creates an ephemeral token for Gemini Live API over WebSockets."""
    import datetime
    url = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
    now = datetime.datetime.now(datetime.timezone.utc)
    expire_time = (now + datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_session_expire_time = (now + datetime.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_full = model if model.startswith("models/") else f"models/{model}"
    payload = {
        "uses": 1,
        "expireTime": expire_time,
        "newSessionExpireTime": new_session_expire_time,
        "bidiGenerateContentSetup": {
            "model": model_full
        }
    }
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json"
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=10)
    if not resp.ok:
        raise Exception(f"Gemini API error {resp.status_code}: {resp.text}")

    data = resp.json()
    token = data.get("token") or data.get("name", "")
    if token.startswith("auth_tokens/"):
        token = token[len("auth_tokens/"):]
    if not token:
        raise Exception(f"Brak pola token w odpowiedzi: {data}")
    return token

def get_gemini_api_key():
    """Zwraca aktywny klucz GEMINI_API_KEY z pamięci lub dynamicznie doładowuje z .env."""
    global GEMINI_API_KEY
    if not GEMINI_API_KEY:
        load_dotenv(override=True)
        GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
    return GEMINI_API_KEY

@app.route("/api/live/config", methods=['GET'])
def get_live_config():
    """Zwraca publiczną konfigurację opcji Gemini Multimodal Live."""
    active_key = get_gemini_api_key()
    return jsonify({
        "gemini_api_key_configured": bool(active_key),
        "default_provider": "google_ai_studio",
        "default_model": "gemini-2.5-flash-native-audio-latest",
        "voices": [
            {"id": "Puck", "name": "Puck (Energetyczny męski)", "gender": "male"},
            {"id": "Charon", "name": "Charon (Głęboki męski)", "gender": "male"},
            {"id": "Fenrir", "name": "Fenrir (Spokojny męski)", "gender": "male"},
            {"id": "Aoede", "name": "Aoede (Ciepły żeński)", "gender": "female"},
            {"id": "Kore", "name": "Kore (Naturalny żeński)", "gender": "female"}
        ],
        "models": [
            {"id": "gemini-2.5-flash-native-audio-latest", "name": "Gemini 2.5 Flash Native Audio"}
        ]
    })


@app.route("/api/live/transcribe", methods=['POST'])
def live_transcribe():
    """Transcribes an audio turn (WAV / PCM) from Gemini Live for display in the chat transcript."""
    u_email = get_user_from_request()
    if not u_email:
        return jsonify({"error": "Brak autoryzacji"}), 401

    audio_file = request.files.get('audio')
    if not audio_file:
        return jsonify({"text": ""}), 200

    audio_bytes = audio_file.read()
    if not audio_bytes or len(audio_bytes) < 300:
        return jsonify({"text": ""}), 200
    if len(audio_bytes) > 4 * 1024 * 1024:
        return jsonify({"error": "Plik audio jest zbyt duży (maks. 4 MB)."}), 413

    ok_q, err_q = enforce_user_ai_quota(u_email, "stt")
    if not ok_q:
        return err_q

    get_gemini_api_key()  # upewnij się, że klucz Gemini jest załadowany
    # Gemini (gemini-3.5-transcribe -> gemini-flash-lite-latest)
    text = transcribe_audio_bytes(
        audio_bytes,
        mime_type="audio/wav",
        user_email=u_email,
        feature="live_transcribe",
        timeout=10
    )

    # Filter out typical Whisper hallucinations for silence/noise
    whisper_hallucinations = [
        "thank you", "thanks for watching", "subtitles by", "amara.org",
        "you", "bye", "see you next time", "thank you for watching", "subscribe"
    ]
    if text.lower().strip().rstrip(".!?") in whisper_hallucinations and len(audio_bytes) < 6000:
        text = ""

    return jsonify({"text": text}), 200


@app.route("/api/live/log-usage", methods=['POST'])
def log_live_usage():
    """Zapisuje zużycie tokenów i czas trwania sesji Gemini Live (Google AI Studio / Vertex AI) do api_usage."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    req_data = request.get_json(silent=True) or {}

    provider = req_data.get("provider", "google_ai_studio")
    service = "vertex_ai" if provider == "vertex_ai" else "google_gemini"
    model = str(req_data.get("model", "gemini-2.5-flash-native-audio-latest"))[:120]
    prompt_tokens = max(0, min(int(req_data.get("prompt_tokens", 0) or 0), 500000))
    completion_tokens = max(0, min(int(req_data.get("completion_tokens", 0) or 0), 500000))
    duration_seconds = max(0.0, min(float(req_data.get("duration_seconds", 0) or 0), 7200.0))

    # Jeśli Gemini nie zwróciło tokenów w ramce WebSocket, estymujemy z czasu sesji
    if prompt_tokens == 0 and completion_tokens == 0 and duration_seconds > 0:
        prompt_tokens = int(duration_seconds * 16)
        completion_tokens = int(duration_seconds * 20)

    log_api_usage(
        user_email=user_email,
        service=service,
        feature="gemini_live_session",
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        quantity=duration_seconds
    )

    # log-usage rejestruje wydatek tokenowy w api_usage (monitor kosztów),
    # natomiast czas subskrypcji użytkownika jest precyzyjnie śledzony w czasie rzeczywistym
    # przez endpoint /api/subscription/track-live-time.
    sub = get_user_subscription(user_email)

    return jsonify({
        "success": True,
        "service": service,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "duration_seconds": duration_seconds,
        "minutes_used": sub.get("live_minutes_used", 0),
        "minutes_remaining": sub.get("minutes_remaining", 0),
        "quota_exceeded": sub.get("minutes_remaining", 0) <= 0
    }), 200


@app.route("/api/live/save-key", methods=['POST'])
def save_live_key():
    """Zapisuje klucz GEMINI_API_KEY serwera (wyłącznie administrator)."""
    global GEMINI_API_KEY
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    if not is_admin(user_email):
        return jsonify({"error": "Tylko administrator może zmieniać klucz API serwera."}), 403

    req_data = request.get_json(silent=True) or {}
    key = req_data.get("api_key", "").strip()
    if not key:
        return jsonify({"error": "Klucz API nie może być pusty"}), 400

    GEMINI_API_KEY = key
    os.environ["GEMINI_API_KEY"] = key

    # Zapisz również do pliku .env w katalogu backendu
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    try:
        lines = []
        key_found = False
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            new_lines = []
            for line in lines:
                if line.startswith("GEMINI_API_KEY="):
                    new_lines.append(f'GEMINI_API_KEY="{key}"\n')
                    key_found = True
                else:
                    new_lines.append(line)
            lines = new_lines
        if not key_found:
            lines.append(f'\nGEMINI_API_KEY="{key}"\n')
        with open(env_path, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except Exception as e:
        print(f"Błąd zapisu klucza do .env: {e}")

    return jsonify({"success": True, "message": "Klucz Gemini API został pomyślnie zapisany."})

@app.route("/api/live/token", methods=['POST', 'GET'])
def get_live_token():
    """Generuje token efemeryczny dla połączenia WebSocket z Gemini Live API (Google AI Studio)."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "live_token")
    if not ok_q:
        return err_q
    req_data = request.get_json(silent=True) or {}

    # Sprawdzenie twardego limitu minut sesji Live AI
    sub = get_user_subscription(user_email)
    if sub.get("minutes_remaining", 0) <= 0:
        return jsonify({
            "error": "QUOTA_EXCEEDED",
            "message": "Twój limit minut sesji Live AI został wyczerpany. Uaktualnij pakiet do Pro lub Intensive, aby kontynuować rozmowę!",
            "tier": sub.get("tier"),
            "minutes_used": sub.get("live_minutes_used"),
            "total_minutes_allowed": sub.get("total_minutes_allowed"),
            "minutes_remaining": 0
        }), 403

    model = req_data.get("model", "gemini-2.5-flash-native-audio-latest")
    custom_api_key = req_data.get("api_key", "").strip()

    active_key = custom_api_key or get_gemini_api_key()
    if not active_key:
        return jsonify({
            "error": "NO_API_KEY",
            "message": "Brak skonfigurowanego klucza GEMINI_API_KEY na serwerze. Możesz podać własny klucz w oknie ustawień Live Chat."
        }), 400

    try:
        token = create_gemini_ephemeral_token(active_key, model=model)
        log_api_usage(user_email, "google_gemini", "live_session_token", model, 0, 0, 1)
        remaining_secs = int(sub.get("minutes_remaining", 0) * 60)
        return jsonify({
            "token": token,
            "model": model,
            "ws_url": f"wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained?access_token={token}",
            "provider": "google_ai_studio",
            "remaining_seconds": remaining_secs,
            "minutes_remaining": sub.get("minutes_remaining", 0),
            "tier": sub.get("tier")
        })
    except Exception as e:
        print(f"Error creating ephemeral token: {e}")
        return jsonify({"error": f"Błąd tworzenia tokena efemerycznego: {str(e)}"}), 500

@app.route("/api/live/vertex-token", methods=['POST', 'GET'])
def get_vertex_live_token():
    """Generuje token OAuth2 dla połączenia z Vertex AI (wyłącznie administrator)."""
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Wymagane zalogowanie"}), 401
    if not is_admin(user_email):
        return jsonify({"error": "Tryb Vertex AI OAuth jest dostępny wyłącznie dla administratora."}), 403
    req_data = request.get_json(silent=True) or {}

    # Sprawdzenie twardego limitu minut sesji Live AI
    sub = get_user_subscription(user_email)
    if sub.get("minutes_remaining", 0) <= 0:
        return jsonify({
            "error": "QUOTA_EXCEEDED",
            "message": "Twój limit minut sesji Live AI został wyczerpany. Uaktualnij pakiet do Pro lub Intensive, aby kontynuować rozmowę!",
            "tier": sub.get("tier"),
            "minutes_used": sub.get("live_minutes_used"),
            "total_minutes_allowed": sub.get("total_minutes_allowed"),
            "minutes_remaining": 0
        }), 403

    try:
        import google.auth
        from google.auth.transport.requests import Request

        creds, project_id = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        creds.refresh(Request())

        region = os.getenv("GCP_REGION", "us-central1")
        ws_url = f"wss://{region}-aiplatform.googleapis.com/ws/google.cloud.aiplatform.v1beta1.LlmBidiService/BidiGenerateContent?access_token={creds.token}"

        log_api_usage(user_email, "vertex_ai", "live_session_token", "gemini-2.5-flash-native-audio-latest", 0, 0, 1)
        remaining_secs = int(sub.get("minutes_remaining", 0) * 60)
        return jsonify({
            "access_token": creds.token,
            "project_id": project_id,
            "region": region,
            "ws_url": ws_url,
            "provider": "vertex_ai",
            "remaining_seconds": remaining_secs,
            "minutes_remaining": sub.get("minutes_remaining", 0),
            "tier": sub.get("tier")
        })
    except Exception as e:
        print(f"Error generating Vertex AI token: {e}")
        return jsonify({"error": f"Błąd generowania tokena Vertex AI: {str(e)}"}), 500



@app.route("/api/send-chat-summary-email", methods=['POST'])
def send_chat_summary_email():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    ok_q, err_q = enforce_user_ai_quota(user_email, "email")
    if not ok_q:
        return err_q

    data = request.get_json(silent=True) or {}
    recipient_email = (data.get('recipient_email') or '').strip()
    summary = data.get('summary', {})

    if not recipient_email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient_email) or not summary:
        return jsonify({"error": "Poprawny adres e-mail odbiorcy i podsumowanie są wymagane."}), 400
    
    if not all([EMAIL_HOST, EMAIL_USERNAME, EMAIL_PASSWORD]):
        return jsonify({"error": "Brak konfiguracji poczty na serwerze (EMAIL_USERNAME/EMAIL_PASSWORD). Skonfiguruj zmienne w Cloud Run (GCP)."}), 400

    issues = summary.get("issues", [])
    vocabulary = summary.get("vocabulary", [])
    feedback_pl = summary.get("feedback_pl", "")
    avg_score = summary.get("average_score", 0)

    email_html = f"""
    <html>
      <body style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #f8fafc; color: #1e293b; padding: 20px; line-height: 1.6;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; border-radius: 12px; border: 1px solid #e2e8f0; padding: 30px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
          <h2 style="color: #1a73e8; margin-top: 0; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px;">Podsumowanie Lekcji Głosowej AI</h2>
          
          <div style="background-color: #f1f5f9; padding: 15px; border-radius: 6px; margin-bottom: 20px;">
            <p style="margin: 0; font-size: 1.1rem; font-weight: bold; color: #1e293b;">
              Średni wynik sesji: <span style="color: #1a73e8; font-size: 1.3rem;">{avg_score}/100</span>
            </p>
            <p style="margin: 10px 0 0 0; color: #475569;">
              {feedback_pl}
            </p>
          </div>
    """

    if issues:
        email_html += """
          <h3 style="color: #334155; margin-bottom: 15px; border-bottom: 1px solid #e2e8f0; padding-bottom: 5px;">🗣️ Zagadnienia do utrwalenia:</h3>
        """
        for item in issues:
            email_html += f"""
              <div style="border: 1px solid #fee2e2; border-radius: 8px; padding: 15px; margin-bottom: 15px; background-color: #fff5f5;">
                <p style="margin: 0 0 5px 0; color: #b91c1c; font-weight: bold;">❌ Twoja wersja: <span style="font-weight: normal; font-style: italic;">"{item.get('original')}"</span></p>
                <p style="margin: 0 0 10px 0; color: #15803d; font-weight: bold;">👉 Sugerowana wersja: <span style="font-weight: normal; font-style: italic;">"{item.get('corrected')}"</span></p>
                <p style="margin: 0; font-size: 0.95rem; color: #475569;">💡 <strong>Wyjaśnienie:</strong> {item.get('explanation_pl')}</p>
              </div>
            """

    if vocabulary:
        email_html += """
          <h3 style="color: #334155; margin-bottom: 15px; border-bottom: 1px solid #e2e8f0; padding-bottom: 5px;">📓 Słownictwo z lekcji:</h3>
        """
        for item in vocabulary:
            email_html += f"""
              <div style="border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px; margin-bottom: 10px; background-color: #fafafa; display: flex; justify-content: space-between;">
                <strong style="color: #0f172a;">{item.get('word')}</strong>
                <span style="color: #475569;">— {item.get('translation')}</span>
              </div>
            """

    email_html += """
          <div style="margin-top: 30px; border-top: 2px solid #e2e8f0; padding-top: 15px; font-size: 0.85rem; color: #94a3b8; text-align: center;">
            Wiadomość wygenerowana automatycznie przez Twój projekt AI English Buddy.
          </div>
        </div>
      </body>
    </html>
    """

    try:
        with smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=15) as server:
            server.starttls()
            server.login(EMAIL_USERNAME, EMAIL_PASSWORD)

            msg = MIMEText(email_html, 'html', 'utf-8')
            msg['Subject'] = f"Podsumowanie Lekcji Głosowej AI - {avg_score}/100"
            msg['From'] = EMAIL_USERNAME
            msg['To'] = recipient_email

            server.sendmail(EMAIL_USERNAME, [recipient_email], msg.as_string())
        return jsonify({"message": "Wiadomość e-mail została wysłana."}), 200
    except smtplib.SMTPAuthenticationError as e:
        print(f"Błąd uwierzytelniania SMTP: {e}")
        return jsonify({"error": "Błąd logowania do poczty. Dla konta Gmail musisz użyć Hasła Aplikacji (App Password) zamiast zwykłego hasła."}), 400
    except Exception as e:
        print(f"Error sending chat summary email: {e}")
        return jsonify({"error": f"Nie udało się wysłać e-maila: {str(e)}"}), 500

@app.route("/api/user-permissions", methods=['GET'])
def get_user_permissions():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    try:
        user_ref = db.collection('users').document(user_email).get()
        if not user_ref.exists:
            return jsonify({"error": "Użytkownik nie istnieje"}), 404
        user_data = user_ref.to_dict()
        return jsonify({
            "access_hybrid": user_data.get("access_hybrid", False),
            "access_openai_full": user_data.get("access_openai_full", False)
        }), 200
    except Exception as e:
        print(f"Error fetching user permissions: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/request-mode-access", methods=['POST'])
def request_mode_access():
    user_email = get_user_from_request()
    if not user_email:
        return jsonify({"error": "Brak autoryzacji"}), 401
    data = request.get_json() or {}
    requested_mode = data.get("mode", "")
    if requested_mode not in ['hybrid', 'openai_full']:
        return jsonify({"error": "Niepoprawny tryb"}), 400
    try:
        host_url = request.host_url.rstrip('/')
        grant_sig = _sign_mode_grant_token(user_email, requested_mode)
        confirm_url = f"{host_url}/api/grant-mode-access?email={urllib.parse.quote(user_email)}&mode={urllib.parse.quote(requested_mode)}&token={urllib.parse.quote(grant_sig)}"
        subject = f"[Speakling] Prosba o dostep do trybu {requested_mode} od {user_email}"
        email_html = f"""
        <html>
          <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2>Prośba o odblokowanie trybu AI</h2>
            <p>Użytkownik <strong>{user_email}</strong> poprosił o dostęp do trybu: <strong>{requested_mode}</strong>.</p>
            <p>Aby przyznać dostęp, kliknij poniższy przycisk:</p>
            <div style="margin-top: 20px;">
              <a href="{confirm_url}" style="background-color: #4CAF50; color: white; padding: 12px 24px; text-decoration: none; border-radius: 5px; font-weight: bold; display: inline-block;">Zezwól / Udziel dostępu</a>
            </div>
          </body>
        </html>
        """
        with smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=15) as server:
            server.starttls()
            server.login(EMAIL_USERNAME, EMAIL_PASSWORD)
            msg = MIMEText(email_html, 'html', 'utf-8')
            msg['Subject'] = subject
            msg['From'] = EMAIL_USERNAME
            msg['To'] = EMAIL_USERNAME
            server.sendmail(EMAIL_USERNAME, [EMAIL_USERNAME], msg.as_string())
        return jsonify({"message": "Prośba została wysłana."}), 200
    except Exception as e:
        print(f"Error requesting mode access: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/grant-mode-access", methods=['GET'])
def grant_mode_access():
    email = request.args.get("email", "").strip().lower()
    mode = request.args.get("mode", "").strip()
    token = request.args.get("token", "").strip()
    admin_email = get_user_from_request()
    if not ((admin_email and is_admin(admin_email)) or _verify_mode_grant_token(email, mode, token)):
        return "Brak autoryzacji", 403
    if not email or mode not in ['hybrid', 'openai_full']:
        return "Niepoprawne parametry", 400
    try:
        field_name = "access_hybrid" if mode == "hybrid" else "access_openai_full"
        db.collection('users').document(email).update({
            field_name: True
        })
        return f"""
        <html>
          <body style="font-family: Arial, sans-serif; text-align: center; margin-top: 50px; padding: 20px;">
            <div style="border: 1px solid #c3e6cb; background-color: #d4edda; color: #155724; padding: 20px; border-radius: 8px; max-width: 500px; margin: 0 auto;">
              <h1 style="margin-top: 0;">Dostęp przyznany!</h1>
              <p>Użytkownik <strong>{email}</strong> otrzymał dostęp do trybu: <strong>{mode}</strong>.</p>
            </div>
          </body>
        </html>
        """
    except Exception as e:
        return f"Błąd podczas przyznawania dostępu: {str(e)}", 500


# ==============================================================================
# AUTOPILOT — Asystent Regulacji Emocji i Ćwiczeń Wideo (FB & Instagram Reels)
# ==============================================================================

DEFAULT_AUTOPILOT_REELS = [
    {
        "id": "reel_physiological_sigh",
        "title": "Fizjologiczne Westchnięcie (Reset stresu w 30 sekund)",
        "emotion_tags": ["stres", "napięcie", "lęk", "panika", "wysokie tętno", "klatka piersiowa"],
        "goal": "Natychmiastowe obniżenie tętna i wyłączenie reakcji walki lub ucieczki",
        "duration_sec": 60,
        "steps": [
            "Wykonaj głęboki wdech nosem (ok. 80% pojemności płuc).",
            "Bez wypuszczania powietrza dobierz drugi, krótki wdech nosem do pełna.",
            "Wypuszczaj powietrze bardzo powoli ustami przez 6–8 sekund.",
            "Powtórz cykl 3 razy — poczujesz natychmiastowe rozluźnienie barków."
        ],
        "why_it_works": "Podwójny wdech otwiera zapadnięte pęcherzyki płucne i maksymalizuje wyrzut CO2, co pobudza nerw błędny do natychmiastowego zwolnienia akcji serca.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Oddech i Układ Nerwowy"
    },
    {
        "id": "reel_panoramic_vision",
        "title": "Widzenie Panoramiczne (Wyłączenie gonitwy myśli)",
        "emotion_tags": ["przebodźcowanie", "gonitwa myśli", "chaos", "ekran", "zmęczenie psychiczne", "overthinking"],
        "goal": "Przełączenie mózgu z trybu tunelowego (stresowego) w stan spokoju i otwartości",
        "duration_sec": 90,
        "steps": [
            "Patrząc przed siebie w jeden punkt, nie poruszaj gałkami ocznymi.",
            "Rozszerz uwagę na boki — spróbuj jednocześnie dostrzec ściany po lewej i prawej stronie oraz sufit.",
            "Utrzymaj miękki, szeroki wzrok przez 60 sekund, oddychając spokojnie nosem."
        ],
        "why_it_works": "Widzenie tunelowe jest biologicznie powiązane z wyrzutem adrenaliny. Rozszerzenie pola widzenia na obwód mechanicznie hamuje aktywność ciała migdałowatego.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Układ Wzrokowy i Fokus"
    },
    {
        "id": "reel_box_breathing",
        "title": "Oddech Pudełkowy 4-4-4-4 (Fokus pod presją)",
        "emotion_tags": ["rozproszenie", "brak skupienia", "egzamin", "rozmowa kwalifikacyjna", "trema", "prezentacja"],
        "goal": "Odzyskanie zimnej krwi i ostrej koncentracji przed ważnym zadaniem",
        "duration_sec": 120,
        "steps": [
            "Wdech nosem przez 4 sekundy.",
            "Zatrzymaj powietrze w płucach na 4 sekundy.",
            "Równy wydech przez 4 sekundy.",
            "Zatrzymaj na bezdechu po wydechu przez 4 sekundy."
        ],
        "why_it_works": "Stosowany przez operatorów jednostek specjalnych protokół stabilizuje poziom CO2 we krwi i przywraca kontrolę kory przedczołowej nad emocjami.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Koncentracja i Trema"
    },
    {
        "id": "reel_somatic_shake",
        "title": "Somatyczne Strzepanie Napięcia (Reset po konflikcie lub złości)",
        "emotion_tags": ["złość", "frustracja", "gniew", "irytacja", "sztywność karku", "agresja"],
        "goal": "Fizyczne rozładowanie kortyzolu i adrenaliny zgromadzonej w mięśniach",
        "duration_sec": 60,
        "steps": [
            "Wstań i zacznij energicznie potrząsać dłońmi oraz nadgarstkami przez 15 sekund.",
            "Przenieś ruch na ramiona, barki i całe tułowie, lekko sprężynując na piętach.",
            "Zrób głośny wydech z dźwiękiem ulgi i zatrzymaj się na 15 sekund, obserwując mrowienie w dłoniach."
        ],
        "why_it_works": "Zwierzęta w naturze po ucieczce przed drapieżnikiem dosłownie wytrzęsają napięcie z układu mięśniowo-powięziowego, zamykając cykl reakcji stresowej.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Praca z Ciałem (Somatyka)"
    },
    {
        "id": "reel_dopamine_microstart",
        "title": "Protokół 120 Sekund (Przełamanie paraliżu i prokrastynacji)",
        "emotion_tags": ["prokrastynacja", "brak energii", "lenistwo", "przytłoczenie", "paraliż decyzyjny", "brak motywacji"],
        "goal": "Uruchomienie pętli dopaminowej i bezbolesne wejście w działanie",
        "duration_sec": 120,
        "steps": [
            "Wybierz tylko jeden, najmniejszy fizyczny krok zadania (np. otwarcie dokumentu i napisanie jednego zdania).",
            "Obiecaj sobie, że po 120 sekundach masz pełne prawo przerwać.",
            "Skieruj wzrok w jeden punkt na ekranie na 15 sekund przed startem, aby podnieść poziom noradrenaliny."
        ],
        "why_it_works": "Opór przed startem wynika z nadaktywności kory zakrętu obręczy. Kontrakt na 2 minuty omija barierę lęku, a rozpoczęcie ruchu wyzwala dopaminę podtrzymującą działanie.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Motywacja i Dopamina"
    },
    {
        "id": "reel_478_sleep_reset",
        "title": "Technika 4-7-8 (Wieczorne wyciszenie i bezsenność)",
        "emotion_tags": ["bezsenność", "wieczór", "sen", "zmęczenie", "niepokój wieczorny", "wyciszenie"],
        "goal": "Głęboka aktywacja układu przywspółczulnego przed snem lub odpoczynkiem",
        "duration_sec": 120,
        "steps": [
            "Umieść czubek języka za górnymi zębami.",
            "Wciągaj powietrze cicho nosem przez 4 sekundy.",
            "Wstrzymaj oddech na 7 sekund.",
            "Wydychaj powoli ustami przez 8 sekund. Powtórz 4 cykle."
        ],
        "why_it_works": "Wydłużony dwukrotnie wydech względem wdechu działa jak naturalny środek uspokajający dla układu nerwowego, obniżając ciśnienie krwi.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Sen i Regeneracja"
    },
    {
        "id": "reel_vagus_neck_release",
        "title": "Stymulacja Nerwu Błędnego (Wzrokowo-Karkowy Reset)",
        "emotion_tags": ["napięcie karku", "ból głowy", "zamrożenie", "odcięcie", "apatia", "smutek"],
        "goal": "Odblokowanie nerwu błędnego i przywrócenie poczucia bezpieczeństwa w ciele",
        "duration_sec": 90,
        "steps": [
            "Spleć dłonie z tyłu głowy i oprzyj potylicę w dłoniach.",
            "Nie obracając głowy, skieruj same oczy maksymalnie w prawo i utrzymaj je tam przez 30 sekund, aż pojawi się naturalne westchnięcie lub ziewnięcie.",
            "Powtórz to samo, kierując oczy maksymalnie w lewo przez 30 sekund."
        ],
        "why_it_works": "Ćwiczenie Stanleya Rosenberga bezpośrednio rozluźnia mięśnie podpotyliczne i stymuluje brzuszny nerw błędny odpowiedzialny za stan spokoju społecznego.",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Nerw Błędny i Somatyka"
    },
    {
        "id": "reel_dual_nback_focus",
        "title": "Rozgrzewka Bufora Pamięci Roboczej (dlPFC)",
        "emotion_tags": ["mgła mózgowa", "brain fog", "nauka", "pamięć", "zapominanie", "rozkojarzenie"],
        "goal": "Aktywacja grzbietowo-bocznej kory przedczołowej przed nauką lub pracą koncepcyjną",
        "duration_sec": 90,
        "steps": [
            "Przez 60 sekund wymieniaj na głos jak najwięcej słów na jedną wylosowaną literę (np. 'K', bez imion).",
            "Następnie przez 30 sekund śledź wzrokiem 4 rogi pomieszczenia, przypisując każdemu kolejną cyfrę w pamięci."
        ],
        "why_it_works": "Wymuszenie szybkiego dostępu leksykalnego i przestrzennego zwiększa przepływ krwi i gęstość sygnalizacji dopaminowej w korze przedczołowej (dlPFC).",
        "instagram_url": "https://www.instagram.com/reels/",
        "facebook_url": "https://www.facebook.com/reel/",
        "category": "Kognitywistyka i Pamięć"
    }
]


def get_autopilot_reels_from_db():
    try:
        docs = list(db.collection("autopilot_reels").stream())
        if not docs:
            for item in DEFAULT_AUTOPILOT_REELS:
                db.collection("autopilot_reels").document(item["id"]).set(item)
            return list(DEFAULT_AUTOPILOT_REELS)
        reels = []
        for d in docs:
            data = d.to_dict() or {}
            data["id"] = d.id
            reels.append(data)
        return reels
    except Exception as e:
        print(f"[Autopilot] Fallback do domyślnej bazy rolek: {e}")
        return list(DEFAULT_AUTOPILOT_REELS)


@app.route("/api/autopilot/reels", methods=["GET", "POST"])
def autopilot_reels_handler():
    if request.method == "GET":
        reels = get_autopilot_reels_from_db()
        return jsonify({"reels": reels}), 200

    data = request.get_json() or {}
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify({"error": "Tytuł ćwiczenia / rolki jest wymagany."}), 400

    reel_id = data.get("id") or f"reel_{int(time.time())}"
    raw_tags = data.get("emotion_tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

    raw_steps = data.get("steps") or []
    if isinstance(raw_steps, str):
        raw_steps = [s.strip() for s in raw_steps.split("\n") if s.strip()]

    new_reel = {
        "id": reel_id,
        "title": title,
        "category": (data.get("category") or "Regulacja Emocji").strip(),
        "goal": (data.get("goal") or "").strip(),
        "duration_sec": int(data.get("duration_sec") or 60),
        "emotion_tags": raw_tags,
        "steps": raw_steps,
        "why_it_works": (data.get("why_it_works") or "").strip(),
        "instagram_url": (data.get("instagram_url") or "https://www.instagram.com/reels/").strip(),
        "facebook_url": (data.get("facebook_url") or "https://www.facebook.com/reel/").strip(),
        "updated_at": datetime.utcnow().isoformat() + "Z"
    }
    try:
        db.collection("autopilot_reels").document(reel_id).set(new_reel)
    except Exception as e:
        print(f"[Autopilot] Błąd zapisu rolki: {e}")
    return jsonify({"reel": new_reel, "reels": get_autopilot_reels_from_db()}), 200


@app.route("/api/autopilot/reels/<reel_id>", methods=["DELETE"])
def autopilot_delete_reel(reel_id):
    try:
        db.collection("autopilot_reels").document(reel_id).delete()
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"deleted": reel_id, "reels": get_autopilot_reels_from_db()}), 200


@app.route("/api/autopilot/chat", methods=["POST"])
def autopilot_chat():
    data = request.get_json() or {}
    user_message = (data.get("message") or "").strip()
    history = data.get("history") or []
    if not user_message:
        return jsonify({"error": "Wpisz swój obecny stan emocjonalny lub na co szukasz ćwiczenia."}), 400

    reels = get_autopilot_reels_from_db()
    reels_catalog_json = json.dumps(reels, ensure_ascii=False)

    system_prompt = (
        "Jesteś Autopilot AI — empatycznym, konkretnym trenerem neuroregulacji emocji i pracy z ciałem. "
        "Użytkownik opisuje swój obecny stan emocjonalny oraz na co szuka ćwiczenia.\n"
        "Twoim zadaniem jest:\n"
        "1. Ze zrozumieniem i spokojem nazwać stan użytkownika oraz krótko (2-3 zdania) wyjaśnić, co dzieje się w jego układzie nerwowym.\n"
        "2. Dobrać z poniższej BAZY FILMÓW / ROLEK (Facebook & Instagram Reels) od 1 do 2 najlepiej dopasowanych ćwiczeń i dokładnie wyjaśnić dlaczego pomogą w tej sytuacji.\n"
        "3. Zwróć odpowiedź WYŁĄCZNIE jako poprawny obiekt JSON w formacie:\n"
        "{\n"
        '  "reply": "Twoja empatyczna odpowiedź i wskazówka krok po kroku (w języku polskim, z użyciem akapitów)...",\n'
        '  "recommended_reel_ids": ["id_rolki_1", "id_rolki_2"],\n'
        '  "detected_emotion": "Krótka nazwa wykrytego stanu (np. Wysoki stres i napięcie)"\n'
        "}\n\n"
        f"BAZA FILMÓW (ROLKI FB & INSTAGRAM):\n{reels_catalog_json}"
    )

    messages = [{"role": "system", "content": system_prompt}]
    for h in history[-6:]:
        role = "assistant" if h.get("role") == "assistant" else "user"
        content = (h.get("content") or "").strip()
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})

    reply_text = ""
    recommended_ids = []
    detected_emotion = "Regulacja układu nerwowego"

    if gemini_client:
        try:
            resp = gemini_client.chat.completions.create(
                model="gemini-flash-lite-latest",
                messages=messages,
                response_format={"type": "json_object"}
            )
            raw_content = resp.choices[0].message.content or "{}"
            parsed = json.loads(raw_content)
            reply_text = parsed.get("reply") or ""
            recommended_ids = parsed.get("recommended_reel_ids") or []
            detected_emotion = parsed.get("detected_emotion") or detected_emotion
            log_api_usage("gemini-flash-lite-latest", "Autopilot Chat")
        except Exception as e:
            print(f"[Autopilot] Gemini fallback: {e}")

    # Fallback / uzupełnienie dopasowania po słowach kluczowych jeśli AI nie zwróciło ID
    if not recommended_ids:
        msg_lower = user_message.lower()
        scored = []
        for r in reels:
            score = 0
            for tag in r.get("emotion_tags", []):
                if tag.lower() in msg_lower:
                    score += 3
            if any(w in msg_lower for w in r.get("title", "").lower().split()):
                score += 1
            scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        recommended_ids = [scored[0][1]["id"]] if scored else ([reels[0]["id"]] if reels else [])

    reel_map = {r["id"]: r for r in reels}
    recommended_reels = [reel_map[rid] for rid in recommended_ids if rid in reel_map]
    if not recommended_reels and reels:
        recommended_reels = [reels[0]]

    if not reply_text:
        top = recommended_reels[0]
        reply_text = (
            f"Rozumiem, jak się teraz czujesz. Twój układ nerwowy sygnalizuje potrzebę szybkiej regulacji. "
            f"Na podstawie bazy ćwiczeń wideo (Rolki FB & Instagram) najlepiej sprawdzi się teraz **{top['title']}** "
            f"({top['duration_sec']} sekund). Poniżej znajdziesz instrukcję krok po kroku oraz bezpośrednie linki do rolki na Instagramie i Facebooku."
        )

    return jsonify({
        "reply": reply_text,
        "detected_emotion": detected_emotion,
        "recommended_reels": recommended_reels
    }), 200

if __name__ == "__main__":
    # db.create_all() # Nie potrzebne dla Firestore, Firebase zarządza strukturą dokumentów
    # print("Baza danych zainicjalizowana.")
    port = int(os.environ.get("PORT", 5001))
    app.run(debug=True, host='0.0.0.0', port=port)
